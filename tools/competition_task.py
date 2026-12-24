"""任务码与搬运顺序。比赛颜色号独立于 YOLO 类别号。"""
from dataclasses import dataclass
import re
import cv2

COLORS = dict(enumerate(("red", "yellow", "blue", "green", "black", "cyan"), 1))
ZH = dict(zip(COLORS.values(), ("红", "黄", "深蓝", "绿", "黑", "浅蓝")))


@dataclass(frozen=True)
class Job:
    batch: int
    phase: str
    slot: int
    color: str
    ring: int

    @property
    def station(self):
        return {"load":"raw", "process":"process", "retrieve":"process",
                "store":"storage", "stack":"storage"}[self.phase]

    @property
    def uses_ring(self):
        return self.phase in ("process", "store")

    @property
    def to_car(self):
        return self.phase in ("load","retrieve")

    @property
    def label(self):
        action = {"load":"取原料", "process":"放粗加工", "retrieve":"取粗加工",
                  "store":"放暂存", "stack":"同色码垛"}[self.phase]
        return f"第{self.batch}批 · {action} · {ZH[self.color]} · 车位{self.slot}" + (
            f" · {self.ring}号圈" if self.phase != "load" else "")


def parse_task(text):
    code = text.strip().replace("＋","+")
    if not re.fullmatch(r"[1-6]{3}\+[123]{3}(?:\+[1-6]{3}\+[123]{3})?",code):
        raise ValueError("需要 颜色+圈号 或 颜色+圈号+颜色+圈号")
    groups = code.split("+")
    jobs = []
    first = {}
    for batch, (colors, rings) in enumerate(zip(groups[::2],groups[1::2]),1):
        if len(set(colors)) != 3 or set(rings) != set("123"):
            raise ValueError("每批须有三种不同颜色，圈号须为 123 的排列")
        if batch == 1:
            first = dict(zip(colors,rings))
        elif set(colors) != set(first):
            raise ValueError("第二批颜色与第一批不一致，无法同色码垛")
        for phase in ("load","process","retrieve","store" if batch == 1 else "stack"):
            for slot,(color,ring) in enumerate(zip(colors,rings),1):
                jobs.append(Job(batch,phase,slot,COLORS[int(color)],
                                int(first[color] if phase=="stack" else ring)))
    return jobs


class QRScanner:
    def __init__(self, confirmations=2):
        self.reader = cv2.QRCodeDetector()
        self.confirmations = confirmations
        self.reset()

    def reset(self):
        self.candidate = self.locked = self.error = ""
        self.count = 0

    def scan(self, image):
        if self.locked:
            return self.locked, None
        gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
        code, corners, _ = self.reader.detectAndDecode(gray)
        if not code:
            enlarged = cv2.resize(gray,None,fx=1.6,fy=1.6,interpolation=cv2.INTER_CUBIC)
            code, corners, _ = self.reader.detectAndDecode(enlarged)
            if corners is not None:
                corners /= 1.6
        code = code.strip().replace("＋","+")
        self.error = ""
        if code:
            try:
                parse_task(code)
            except ValueError as exc:
                self.error = str(exc)
                code = ""
        self.count = self.count+1 if code and code == self.candidate else int(bool(code))
        self.candidate = code
        if self.count >= self.confirmations and code:
            self.locked = code
        return self.locked, corners
