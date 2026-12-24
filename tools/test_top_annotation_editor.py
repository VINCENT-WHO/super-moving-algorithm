"""在独立临时目录验证交互和同步，不接触正式标签。"""
import csv
import json
from pathlib import Path
import tempfile
import tkinter as tk
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import zipfile

from PIL import Image
from top_annotation_editor import Editor
from top_annotation_store import Store, DEFAULT, commit, ellipse, label, dumps, as_csv, FIELDS


class TestEditor(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name)
        root = self.path
        (root / "data.yaml").write_text("train: images/train\nval: images/val\n")
        (root / "review.html").write_bytes((DEFAULT / "review.html").read_bytes())
        doc = json.loads((DEFAULT / "annotations.json").read_text("utf8"))
        doc["frames"] = []
        rows, centers = [], []
        for part, i in [("train", "v00_f00015"), ("val", "v08_f00370")]:
            png = f"images/{part}/{i}.png"
            txt = f"labels/{part}/{i}.txt"
            (root / png).parent.mkdir(parents=True)
            (root / txt).parent.mkdir(parents=True)
            Image.new("RGB", (640,480)).save(root / png)
            o = ellipse(180, 240, 60, 43, 5, 1)
            o["check_first"] = True
            doc["frames"].append(dict(id=i, objects=[o], image=png, split=part,
                                      source_video="test.mp4", frame_index=0, time_s=0))
            rows.append(dict(image_id=i, decision="keep"))
            centers.append(dict(image_id=i, split=part, **o))
            (root / txt).write_text(label(o)+"\n")
            (root / f"labels/{part}.cache").touch()
        (root / "annotations.json").write_bytes(dumps(doc))
        (root / "selection.csv").write_bytes(as_csv(rows, list(rows[0])))
        (root / "centers.csv").write_bytes(as_csv(centers, FIELDS))
        self.store = Store(root)
        self.addCleanup(self.store.lock.close)

    def test_edit(self):
        root = tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)
        root.attributes("-alpha",0)
        ui = Editor(root,self.store)
        root.deiconify()
        root.update()
        def drag(x,y,u,v):
            def point(x,y):
                px, py = ui.point(x,y)
                return SimpleNamespace(x=px,y=py)
            ui.press(point(x,y))
            ui.motion(point(u,v))
            ui.release(point(u,v))
        ui.priority.set(True)
        ui.filter()
        drag(180,240,190,245)
        self.assertEqual(ui.objects[0]["cx"],190)
        ui.undo()
        self.assertEqual(ui.objects[0]["cx"],180)
        ui.add()
        drag(360,210,400,210)
        self.assertEqual(len(ui.objects),2)
        ui.delete()
        self.assertEqual(len(ui.objects),1)
        ui.undo()
        ui.confirm()
        self.assertEqual(len(ui.items),1)
        self.assertFalse((self.path/"labels/train.cache").exists())
        self.assertTrue((self.path/"labels/val.cache").exists())
        frames = json.loads((self.path/"annotations.json").read_text("utf8"))["frames"]
        html = (self.path/"review.html").read_text("utf8")
        self.assertEqual(json.JSONDecoder().raw_decode(html.split("const frames=")[1])[0],frames)
        self.assertIn("已复核 · 已修改",html)
        path = "labels/train/v00_f00015.txt"
        objs = frames[0]["objects"]
        self.assertEqual([label(o) for o in objs],(self.path/path).read_text().splitlines())
        self.assertEqual(len(list(csv.DictReader((self.path/"centers.csv").read_text("utf-8-sig").splitlines()))),3)
        with zipfile.ZipFile(self.path/".editor/original.zip") as backup:
            self.assertEqual(len(backup.read(path).splitlines()),1)
        ui.discard()
        ui.save()
        self.assertFalse((self.path/"images/val/v08_f00370.png").exists())
        ui.reset()
        ui.status.current(4)
        ui.filter()
        ui.discard()
        ui.save()
        self.assertTrue((self.path/"images/val/v08_f00370.png").exists())
        self.store.lock.close()
        fresh = Store(self.path)
        self.addCleanup(fresh.lock.close)
        self.assertEqual(fresh.records,self.store.records)

    def test_rollback(self):
        original = Path.replace
        def fail_second(path, target):
            if path.name == "second":
                raise PermissionError("test")
            return original(path,target)
        with patch.object(Path,"replace",fail_second):
            with self.assertRaises(PermissionError):
                commit(self.path, {"first":b"1","second":b"2"})
        self.assertFalse((self.path/"first").exists())


if __name__ == "__main__":
    unittest.main()

