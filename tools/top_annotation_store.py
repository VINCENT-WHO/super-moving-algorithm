"""顶面标注持久化。只写本地数据目录，保留原始标注快照与可恢复的废弃帧。"""
import csv
import io
import json
import math
import os
import re
import shutil
import zipfile
from copy import deepcopy
from pathlib import Path

import numpy as np

DEFAULT = Path(__file__).resolve().parents[1] / "datasets" / "material_top_v1_1"
NAMES = ["yellow", "cyan", "black", "green", "red", "blue"]
CN = ["黄", "浅青蓝", "黑", "绿", "红", "深蓝"]
GEOM = ("cx", "cy", "a", "b", "angle_deg")
FIELDS = ["image_id", "split", "class_id", "color", "color_zh", *GEOM, "fit_score", "check_first"]
STATE = "review_progress.json"
META = ["annotations.json", "centers.csv", "selection.csv", "review.html", STATE, "validation.json"]


def dumps(obj):
    return json.dumps(obj, ensure_ascii=False, indent=2, allow_nan=False).encode("utf8")


def as_csv(rows, fields):
    stream = io.StringIO(newline="")
    writer = csv.DictWriter(stream, fieldnames=fields, extrasaction="ignore")
    writer.writeheader()
    writer.writerows(rows)
    return stream.getvalue().encode("utf-8-sig")


def set_color(obj, c):
    obj.update(class_id=c, color=NAMES[c], color_zh=CN[c])


def ellipse(cx, cy, a, b, angle, c):
    if b > a:
        a, b, angle = b, a, angle + 90
    obj = dict(zip(GEOM, (round(float(k), 3) for k in (cx, cy, a, b, angle % 180))))
    obj["angle_deg"] %= 180
    set_color(obj, c)
    obj.update(fit_score=None, check_first=False)
    return obj


def polygon(o):
    x, y, a, b, deg = (o[k] for k in GEOM)
    t = math.radians(deg)
    cs, sn = math.cos(t), math.sin(t)
    phi = np.arange(96) * np.pi / 48
    u, v = a * np.cos(phi), b * np.sin(phi)
    return np.column_stack((x+cs*u-sn*v, y+sn*u+cs*v))


def valid(o, width=640, height=480):
    x, y, a, b, angle = (o[k] for k in GEOM)
    if not all(math.isfinite(t) for t in (x, y, a, b, angle)) or not a >= b >= 2:
        return False
    t = math.radians(angle)
    dx = math.hypot(a*math.cos(t), b*math.sin(t))
    dy = math.hypot(a*math.sin(t), b*math.cos(t))
    return dx <= x <= width-1-dx and dy <= y <= height-1-dy


def label(o):
    coords = polygon(o) / [640, 480]
    return str(o["class_id"]) + " " + " ".join(f"{v:.8f}" for v in coords.flat)


def update_page(html, frames, progress):
    # 只替换内嵌的标注数据和动态计数，保留原页面的样式和筛选功能。
    before, after = html.split("const frames=", 1)
    _, end = json.JSONDecoder().raw_decode(after)
    tail = after[end:]
    page = before + "const frames=" + json.dumps(
        frames, ensure_ascii=False, separators=(",", ":")
    ).replace("</", "<\\/") + tail
    n = sum(len(r["objects"]) for r in frames)
    stars = sum(o["check_first"] for r in frames for o in r["objects"])
    page = re.sub(r"[\d,]+ 帧　[\d,]+ 个顶面　<b>\d+ 个优先复核",
                  f"{len(frames):,} 帧　{n:,} 个顶面　<b>{stars} 个优先复核", page)
    for key, title in (("corrected", "已修正"), ("added", "新补标")):
        num = sum(r.get("revision") == key for r in frames)
        page = re.sub(title+r" \d+ 帧", f"{title} {num} 帧", page)
    # 将编辑器的复核状态写入只读页，不改动其 frames 数组结构。
    marks = {i: ("已复核" if p["reviewed"] else "待复核") + (" · 已修改" if p["modified"] else "")
             for i, p in progress.items() if not p["rejected"]}
    state_js = "const editorStatus=" + json.dumps(marks, ensure_ascii=False, separators=(",", ":")) + ";"
    if "const editorStatus=" not in page:
        page = page.replace("const frames=", state_js+"\nconst frames=", 1)
        page = page.replace("el('source').textContent=(f.split", "el('source').textContent=editorStatus[f.id]+'  /  '+(f.split")
        page = page.replace("changeList();go(frames.findIndex(f=>f.id==='v06_f02410'));",
                            "changeList();go(Math.max(0,frames.findIndex(f=>f.id==='v06_f02410')));")
    else:
        page = re.sub(r"const editorStatus=.*?;", lambda _: state_js, page, count=1)
    return page


def acquire(root):
    """窗口之间使用操作系统文件锁，进程退出即释放。"""
    home = root / ".editor"
    home.mkdir(exist_ok=True)
    lock = (home / "editor.lock").open("a+b")
    lock.seek(0)
    try:
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        lock.close()
        raise RuntimeError("该数据集已有编辑窗口，请先关闭原窗口。") from None
    return lock


def recover(root):
    folder = root / ".editor" / "transaction"
    marker = folder / "pending.json"
    if marker.exists():
        plan = json.loads(marker.read_text("utf8"))
        for rel, existed in plan.items():
            p = root / rel
            if existed:
                p.parent.mkdir(parents=True, exist_ok=True)
                original = folder / "before" / rel
                if not p.exists() or p.read_bytes() != original.read_bytes():
                    shutil.copyfile(original, p)
            else:
                p.unlink(missing_ok=True)
        marker.unlink()
    if folder.exists():
        shutil.rmtree(folder)


def commit(root, writes):
    """全部文件先暂存再替换。出现异常时按提交前的副本回滚。"""
    folder = root / ".editor" / "transaction"
    recover(root)
    folder.mkdir(parents=True)
    plan = {}
    for name, data in writes.items():
        p = root / name
        plan[name] = p.exists()
        if plan[name]:
            copy = folder / "before" / name
            copy.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(p, copy)
        if data is not None:
            dest = folder / "after" / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
    tmp = folder / "pending.tmp"
    tmp.write_bytes(dumps(plan))
    marker = folder / "pending.json"
    tmp.replace(marker)
    try:
        for name, data in writes.items():
            p = root / name
            if data is None:
                p.unlink(missing_ok=True)
            else:
                p.parent.mkdir(parents=True, exist_ok=True)
                (folder / "after" / name).replace(p)
        marker.unlink()
    except BaseException:
        recover(root)
        raise
    shutil.rmtree(folder, ignore_errors=True)


class Store:
    def __init__(self, root=DEFAULT):
        self.root = Path(root).resolve()
        if not (self.root / "data.yaml").is_file():
            raise ValueError("请指定 material_top_v1_1 数据集目录。")
        self.lock = acquire(self.root)
        try:
            recover(self.root)
            self.load()
        except BaseException:
            self.lock.close()
            raise

    def load(self):
        read = lambda name: (self.root / name).read_text("utf-8-sig")
        self.doc = json.loads(read("annotations.json"))
        if self.doc["classes"] != NAMES or [self.doc["width"], self.doc["height"]] != [640, 480]:
            raise ValueError("数据集类别或尺寸与六色顶面标注格式不匹配。")
        self.page = read("review.html")
        self.selection = list(csv.DictReader(io.StringIO(read("selection.csv"))))
        state = json.loads(read(STATE)) if (self.root / STATE).exists() else {}
        self.last = state.get("last")
        self.records = {}
        for r in self.doc.pop("frames") + state.get("excluded", []):
            i = r["id"]
            if (not re.fullmatch(r"v\d+_f\d+", i) or r["split"] not in ("train", "val")
                    or r["image"] != f"images/{r['split']}/{i}.png" or i in self.records):
                raise ValueError(f"图片路径或编号异常 {i}")
            self.records[i] = dict(frame=r, reviewed=False, modified=False, rejected=False,
                                   initial_priority=any(o["check_first"] for o in r["objects"]))
            self.records[i].update(state.get("status", {}).get(i, {}))
        self.ids = sorted(self.records)
        self.on_disk = deepcopy(self.records)
        self.versions = self.stamps()
        self.dirty = set()
        self.history = []
        self.label_stamps = {i: self.label_stamp(i) for i in self.ids}

    def label_stamp(self, i):
        rec = self.on_disk[i]
        folder = self.root / ".editor/excluded" if rec["rejected"] else self.root
        p = folder / "labels" / rec["frame"]["split"] / (i + ".txt")
        st = p.stat()
        return st.st_mtime_ns, st.st_size

    def stamps(self):
        return {n: (self.root/n).stat().st_mtime_ns if (self.root/n).exists() else None for n in META}

    def image(self, i):
        rec = self.on_disk[i]
        prefix = ".editor/excluded/" if rec["rejected"] else ""
        return self.root / (prefix + rec["frame"]["image"])

    def change(self, i, objects=None, *, review=False, discard=False):
        rec = self.records[i]
        old = deepcopy(rec)
        if objects is not None and objects != rec["frame"]["objects"]:
            rec["frame"]["objects"] = deepcopy(objects)
            rec.update(modified=True, reviewed=False)
        if review:
            rec["reviewed"] = True
            for o in rec["frame"]["objects"]:
                o["check_first"] = False
        if discard:
            rec["rejected"] = not rec["rejected"]
        if old != rec:
            self.history.append((i, old))
            self.mark(i)

    def mark(self, i):
        if self.records[i] == self.on_disk[i]:
            self.dirty.discard(i)
        else:
            self.dirty.add(i)

    def undo(self):
        if self.history:
            i, rec = self.history.pop()
            self.records[i] = rec
            self.mark(i)
            return i

    def backup(self):
        target = self.root / ".editor/original.zip"
        if target.exists():
            return
        tmp = target.with_suffix(".tmp")
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, compresslevel=2) as z:
            for name in META + ["data.yaml"]:
                if (self.root/name).exists():
                    z.write(self.root/name, name)
            for path in (self.root/"labels").glob("*/*.txt"):
                z.write(path, path.relative_to(self.root))
        tmp.replace(target)


    def save(self, last):
        if not self.dirty:
            return
        if self.stamps() != self.versions:
            raise RuntimeError("标注文件在窗口外发生了变化。为避免覆盖，请重新打开编辑器。")
        writes = {}
        splits = set()
        for i in self.dirty:
            if self.label_stamp(i) != self.label_stamps[i]:
                raise RuntimeError(f"{i} 的标签已被外部修改，请重新打开。")
            old, rec = self.on_disk[i], self.records[i]
            r = rec["frame"]
            part = r["split"]
            objects = r["objects"]
            if not rec["rejected"]:
                if not all(valid(o) for o in objects):
                    raise ValueError(f"{i} 的椭圆超出原图或半轴小于 2 px，请调整。")
                if len({tuple(o[k] for k in GEOM) for o in objects}) != len(objects):
                    raise ValueError(f"{i} 中有完全重合的椭圆，请核对。")
            before = ".editor/excluded/" if old["rejected"] else ""
            after = ".editor/excluded/" if rec["rejected"] else ""
            name = f"labels/{part}/{i}.txt"
            lines = (self.root/(before+name)).read_text("ascii").splitlines()
            prev = old["frame"]["objects"]
            if len(lines) != len(prev):
                raise ValueError(f"{i} TXT 与参数表数量不一致，已停止保存。")
            for o, line in zip(prev, lines):
                if (int(line.split()[0]) != o["class_id"] or not np.allclose(
                        np.array(line.split()[1:], float).reshape(-1, 2)*[640,480],
                        polygon(o), rtol=0, atol=.001)):
                    raise ValueError(f"{i} TXT 在外部被修改，请核对后再保存。")
            text = "".join(label(o)+"\n" for o in objects).encode("ascii")
            if before != after:
                if (self.root/(after+name)).exists() or (self.root/(after+r["image"])).exists():
                    raise FileExistsError(f"{i} 的目标位置已有同名文件。")
                writes[after+r["image"]] = self.image(i).read_bytes()
                writes[after+name] = text
                writes[before+r["image"]] = writes[before+name] = None
                splits.add(part)
            elif text.splitlines() != [s.encode("ascii") for s in lines]:
                writes[after+name] = text
                splits.add(part)
        frames, excluded, status = [], [], {}
        for i in self.ids:
            rec = self.records[i]
            (excluded if rec["rejected"] else frames).append(rec["frame"])
            status[i] = {k: v for k, v in rec.items() if k != "frame"}
        selection = [dict(row) for row in self.selection]
        for row in selection:
            if row["image_id"] in status:
                row["decision"] = "discarded" if status[row["image_id"]]["rejected"] else "keep"
        centers = [dict(image_id=r["id"], split=r["split"], **o) for r in frames for o in r["objects"]]
        writes["annotations.json"] = dumps(dict(self.doc, frames=frames))
        writes["centers.csv"] = as_csv(centers, FIELDS)
        writes["selection.csv"] = as_csv(selection, list(selection[0]))
        writes[STATE] = dumps(dict(last=last, status=status, excluded=excluded))
        page = update_page(self.page, frames, status)
        writes["review.html"] = page.encode("utf8")
        for part in splits:
            writes[f"labels/{part}.cache"] = None
        if splits:
            writes["validation.json"] = dumps(dict(status="RECHECK_REQUIRED", images=len(frames),
                                                   instances=len(centers), changed_splits=sorted(splits)))
        self.backup()
        if self.stamps() != self.versions:
            raise RuntimeError("保存期间发现文件被外部程序修改，本次未写入。")
        commit(self.root, writes)
        self.versions = self.stamps()
        self.page = page
        for i in self.dirty:
            self.on_disk[i] = deepcopy(self.records[i])
            self.label_stamps[i] = self.label_stamp(i)
        self.dirty.clear()
        # 保留本次打开以来的撤销历史。已保存的编辑撤销后需再次保存。

