"""回放已复核的验证集，比对旋转后不同输入尺寸。"""
import argparse
import json
import math
import time
from pathlib import Path
import cv2
import numpy as np
from material_yolo import YoloMaterialDetector, ROOT, PREDICT
from competition_vision import Vision,geometry,in_rect


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--stride", type=int, default=1)
    parser.add_argument("--sizes", type=int, nargs="+", default=[640,512,416])
    args = parser.parse_args()
    folder = ROOT / "datasets/material_top_v1_1"
    frames = [r for r in json.loads((folder/"annotations.json").read_text("utf8"))["frames"]
              if r["split"] == "val"][::args.stride]
    model = YoloMaterialDetector()
    import torch
    torch.set_num_threads(4)
    cv2.setNumThreads(2)
    for size in args.sizes:
        engine = Vision()
        engine.model = model
        PREDICT["imgsz"] = size
        timings, errors, false, total = [], [], 0, 0
        for r in frames:
            raw = cv2.imread(str(folder/r["image"]))
            pic = cv2.rotate(raw,cv2.ROTATE_180)
            h,w = pic.shape[:2]
            start = time.perf_counter()
            if size:
                preds = model.detect_raw(pic)
            else:
                preds = engine.process(raw,"material",station_id=r["id"]).items
            timings.append((time.perf_counter()-start)*1000)
            for o in r["objects"]:
                gt = (w-1-o["cx"], h-1-o["cy"])
                if not size and not in_rect(gt,geometry(pic.shape,engine.cfg)[0]):
                    continue
                total += 1
                best = min(((math.dist(p.center,gt),i) for i,p in enumerate(preds)
                            if p.color == o["color"]),default=(math.inf,0))
                if best[0] <= o["b"]:
                    errors.append(best[0])
                    preds.pop(best[1])
            false += len(preds)
        print(size, len(frames), len(errors), "/", total, "extra", false,
              "err px p50/p95", np.percentile(errors,[50,95]) if errors else None,
              "ms p50/p95",np.percentile(timings,[50,95]),flush=True)


if __name__ == "__main__":
    main()
