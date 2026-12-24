"""六色物料的实例分割和顶面椭圆拟合。输入为 OpenCV BGR 原帧。"""

from dataclasses import asdict
from functools import lru_cache
import json
import math
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from time import monotonic

import cv2
import numpy as np

from material_detector import Detection
from material_kalman import CenterTracker, KalmanSettings

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CONFIG = Path(__file__).with_name("material_yolo.json")
PALETTE = {
    "yellow": ("黄", (0, 212, 255)),
    "cyan": ("浅青蓝", (255, 235, 50)),
    "black": ("黑", (225, 225, 225)),
    "green": ("绿", (85, 255, 85)),
    "red": ("红", (60, 65, 255)),
    "blue": ("深蓝", (255, 140, 50)),
}


def load_config(path=DEFAULT_CONFIG):
    cfg = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    cfg["weights"] = (ROOT / cfg["weights"]).resolve()
    if not cfg["weights"].is_file():
        raise ValueError(f"找不到本地模型 {cfg['weights']}")
    for key in ("confidence", "iou"):
        if not 0 < cfg[key] < 1:
            raise ValueError(f"{key} 应在 0 和 1 之间")
    cfg["kalman"] = KalmanSettings(**cfg.get("kalman", {}))
    return cfg


def save_kalman(path, settings):
    """只改滤波项，保留磁盘上的其他配置和相对权重路径。"""
    path = Path(path)
    cfg = json.loads(path.read_text("utf-8-sig"))
    cfg["kalman"] = asdict(settings)
    with NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        temporary = Path(tmp.name)
    try:
        temporary.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf8")
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


@lru_cache(maxsize=1)
def _model(path, mtime_ns):
    # 仅由识别线程调用。先预热再开摄像头，避免启动阶段积压陈旧画面。
    os.environ["YOLO_OFFLINE"] = "true"
    os.environ["YOLO_AUTOINSTALL"] = "false"
    cache = Path(os.getenv("LOCALAPPDATA", Path.home())) / "RobotVision"
    cache.mkdir(parents=True, exist_ok=True)
    os.environ["YOLO_CONFIG_DIR"] = str(cache)
    from ultralytics import YOLO

    net = YOLO(str(path))
    if net.task != "segment" or set(net.names.values()) != set(PALETTE):
        raise ValueError("模型与六色顶面实例分割任务不匹配，请检查权重。")
    net.predict(np.zeros((480, 640, 3), dtype=np.uint8), **PREDICT)
    return net


PREDICT = dict(device="cpu", imgsz=640, rect=True, retina_masks=True,
               save=False, show=False, verbose=False)


def fit_top(mask, color, score):
    """使用与验证一致的最大外轮廓拟合，轴长为直径，中心为原图像素。"""
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
    if not contours:
        return None
    contour = max(contours, key=cv2.contourArea)
    if len(contour) < 5 or cv2.contourArea(contour) <= 0:
        return None
    try:
        center, axes, angle = cv2.fitEllipse(contour)
    except cv2.error:
        return None
    h, w = mask.shape
    if not all(map(math.isfinite, (*center, *axes, angle, score))):
        return None
    if not (0 <= center[0] < w and 0 <= center[1] < h and 0 < min(axes) <= max(axes) <= math.hypot(h, w)):
        return None
    name, bgr = PALETTE[color]
    return Detection(color, name, center, axes, angle, score, bgr)


class YoloMaterialDetector:
    def __init__(self, config=None):
        self.config = load_config() if config is None else config
        path = self.config["weights"]
        self.model = _model(path, path.stat().st_mtime_ns)

        self.tracker = CenterTracker(self.config.get("kalman"))

    def detect(self, frame, *, timestamp=None):
        # 在推理前取时间戳。视频回放使用视频时间，与推理快慢无关。
        now = monotonic() if timestamp is None else timestamp
        return self.tracker.update(self.detect_raw(frame), frame.shape[:2], now)

    def detect_raw(self, frame, *, imgsz=None):
        """单张图片或非连续验证帧，跳过时序滤波。"""
        params = PREDICT if imgsz is None else {**PREDICT, "imgsz": imgsz}
        result = self.model.predict(frame, conf=self.config["confidence"],
                                    iou=self.config["iou"], **params)[0]
        if result.masks is None:
            return []
        masks = result.masks.data.cpu().numpy()
        if masks.shape[1:] != frame.shape[:2] or len(masks) != len(result.boxes):
            raise RuntimeError("掩膜和原图尺寸或目标数不匹配。")
        found = []
        for mask, cls, conf in zip(masks, result.boxes.cls.tolist(), result.boxes.conf.tolist()):
            item = fit_top(mask.astype(np.uint8, copy=False), result.names[int(cls)], conf)
            if item is not None:
                found.append(item)
        return found


