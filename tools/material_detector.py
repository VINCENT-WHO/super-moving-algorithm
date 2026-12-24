"""HSV 选择物料区域，在原始灰度图上寻找顶面的圆边缘。"""

from dataclasses import dataclass
import json
from math import isfinite
from pathlib import Path

import cv2
import numpy as np


@dataclass(frozen=True)
class Detection:
    color: str
    name: str
    center: tuple[float, float]
    axes: tuple[float, float]
    angle: float
    score: float
    draw_bgr: tuple[int, int, int]
    raw_center: tuple[float, float] | None = None
    track_id: int | None = None
    predicted: tuple[float, float] | None = None


def load_config(path):
    """配置中的半径、面积以 reference_size 为基准，按相机尺寸缩放。"""
    with Path(path).open(encoding="utf-8-sig") as file:
        config = json.load(file)
    for key in ("reference_size", "roi", "min_component_area", "radius_min", "radius_max",
                "expected_radius", "hough_edge_threshold", "hough_perfectness",
                "min_color_fraction", "min_edge_support", "min_score", "colors"):
        if key not in config:
            raise ValueError(f"识别配置缺少 {key}")
    dimensions = config["reference_size"]
    if len(dimensions) != 2 or any(not isfinite(x) or x <= 0 for x in dimensions):
        raise ValueError("reference_size 应是两个正数")
    roi = config["roi"]
    if len(roi) != 4 or not (0 <= roi[0] < roi[2] <= 1 and 0 <= roi[1] < roi[3] <= 1):
        raise ValueError("roi 应为归一化的 [左, 上, 右, 下]")
    if not 2 <= config["radius_min"] <= config["expected_radius"] <= config["radius_max"]:
        raise ValueError("半径须满足 2 <= radius_min <= expected_radius <= radius_max")
    for key in ("min_color_fraction", "min_edge_support", "min_score", "hough_perfectness"):
        if not isfinite(config[key]) or not 0 < config[key] < 1:
            raise ValueError(f"{key} 必须在 0 和 1 之间")
    if config["min_component_area"] <= 0 or config["hough_edge_threshold"] <= 0:
        raise ValueError("最小面积与边缘阈值必须为正数")
    # 兼容已有配置。高亮但低饱和度的像素可能失去物料本色，有限度地忽略。
    config.setdefault("highlight_saturation_max", 90)
    config.setdefault("highlight_value_min", 180)
    config.setdefault("max_highlight_fraction", 0.35)
    for key in ("highlight_saturation_max", "highlight_value_min"):
        if not isfinite(config[key]) or not 0 <= config[key] <= 255:
            raise ValueError(f"{key} 必须在 0 到 255 之间")
    if not isfinite(config["max_highlight_fraction"]) or not 0 <= config["max_highlight_fraction"] <= 0.5:
        raise ValueError("max_highlight_fraction 必须在 0 到 0.5 之间")
    if not config["colors"]:
        raise ValueError("至少配置一种颜色")
    seen = set()
    for color in config["colors"]:
        if color["key"] in seen:
            raise ValueError("颜色 key 不能重复")
        seen.add(color["key"])
        if not color["ranges"] or not color["name"]:
            raise ValueError("颜色名称和 HSV 范围不能为空")
        if len(color["bgr"]) != 3 or any(not 0 <= n <= 255 for n in color["bgr"]):
            raise ValueError("显示用 bgr 必须有三个 0 到 255 的数值")
        for lower, upper in color["ranges"]:
            if len(lower) != 3 or len(upper) != 3:
                raise ValueError("HSV 范围必须有 H、S、V 三个分量")
            if any(not 0 <= lo <= hi <= limit for lo, hi, limit in zip(lower, upper, (179, 255, 255))):
                raise ValueError("HSV 范围应满足 H 0–179，S/V 0–255，且下限不超过上限")
    return config


class MaterialDetector:
    def __init__(self, config):
        self.config = config
        angles = np.linspace(0, 2 * np.pi, 96, endpoint=False)
        self.circle_directions = np.column_stack((np.cos(angles), np.sin(angles)))
        yy, xx = np.mgrid[-1:1:19j, -1:1:19j]
        inside = xx * xx + yy * yy < 1
        self.disk_points = np.column_stack((xx[inside], yy[inside]))

    def _evaluate_circle(self, gray, hsv, mask, distance, cx, cy, radius, scale):
        """边缘覆盖率、圆内同色比例、灰度一致性和顶面尺寸共同评价候选。"""
        h, w = gray.shape
        if cx - radius < 1 or cy - radius < 1 or cx + radius > w - 2 or cy + radius > h - 2:
            return None
        border = np.rint(self.circle_directions * radius + (cx, cy)).astype(int)
        edge_support = float(np.mean(distance[border[:, 1], border[:, 0]] <= max(3.0, 3.0 * scale)))
        pixels = np.rint(self.disk_points * radius * 0.82 + (cx, cy)).astype(int)
        matched = mask[pixels[:, 1], pixels[:, 0]] != 0
        samples = hsv[pixels[:, 1], pixels[:, 0]]
        highlights = (~matched &
                      (samples[:, 1] < self.config["highlight_saturation_max"]) &
                      (samples[:, 2] > self.config["highlight_value_min"]))
        # 反光像素不算作另一种颜色，也不能直接算作本色。只缩小分母，并限制
        # 忽略比例，保证仍有足量实际颜色证据，避免白色区域靠少量彩边过关。
        ignored_count = min(int(highlights.sum()), len(matched) * self.config["max_highlight_fraction"])
        color_fraction = float(matched.sum() / (len(matched) - ignored_count))
        if color_fraction < self.config["min_color_fraction"] or edge_support < self.config["min_edge_support"]:
            return None
        # 少量高光不会左右整体灰度分布；侧壁与顶面混在同一个圆内时分位差常增大。
        values = gray[pixels[:, 1], pixels[:, 0]]
        spread = float(np.percentile(values, 85) - np.percentile(values, 15))
        uniformity = np.exp(-spread / 22.0)
        expected = self.config["expected_radius"] * scale
        size_match = np.exp(-((radius - expected) / (0.3 * expected)) ** 2)
        score = float(0.50 * edge_support + 0.25 * color_fraction + 0.15 * uniformity + 0.10 * size_match)
        return score if score >= self.config["min_score"] else None

    def detect(self, frame):
        """每个独立同色连通区域返回一个最可靠顶面，可同屏输出多色、多件。"""
        if frame is None or frame.dtype != np.uint8 or frame.ndim != 3 or frame.shape[2] != 3:
            raise ValueError("识别输入应是 8 位 BGR 图像")
        config = self.config
        height, width = frame.shape[:2]
        # 分辨率改变但视场相同时，像素半径随分辨率同比变化。
        scale = min(width / config["reference_size"][0], height / config["reference_size"][1])
        radius_min = max(3, round(config["radius_min"] * scale))
        radius_max = max(radius_min + 1, round(config["radius_max"] * scale))
        left, top, right, bottom = config["roi"]
        x_start, y_start = round(width * left), round(height * top)
        x_end, y_end = round(width * right), round(height * bottom)
        hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
        gray = cv2.GaussianBlur(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY), (5, 5), 1.0)
        edges = cv2.Canny(gray, config["hough_edge_threshold"] / 2, config["hough_edge_threshold"])
        edge_distance = cv2.distanceTransform(255 - edges, cv2.DIST_L2, 3)
        kernel = np.ones((3, 3), np.uint8)
        detections = []

        for color in config["colors"]:
            mask = np.zeros((height, width), np.uint8)
            for lower, upper in color["ranges"]:
                mask |= cv2.inRange(hsv, np.array(lower, dtype=np.uint8), np.array(upper, dtype=np.uint8))
            mask[:y_start] = 0
            mask[y_end:] = 0
            mask[:, :x_start] = 0
            mask[:, x_end:] = 0
            mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, kernel)
            mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel)
            contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
            for contour in contours:
                if cv2.contourArea(contour) < config["min_component_area"] * scale * scale:
                    continue
                x, y, w, h = cv2.boundingRect(contour)
                if min(w, h) < radius_min * 1.5:
                    continue
                padding = max(6, round(8 * scale))
                x0, y0 = max(x_start, x - padding), max(y_start, y - padding)
                x1, y1 = min(x_end, x + w + padding), min(y_end, y + h + padding)
                # 颜色掩膜只用于选区域。直接在带硬边的掩膜上找圆会把分割边界当顶面。
                circles = cv2.HoughCircles(
                    gray[y0:y1, x0:x1], cv2.HOUGH_GRADIENT_ALT, dp=1, minDist=radius_min,
                    param1=config["hough_edge_threshold"], param2=config["hough_perfectness"],
                    minRadius=radius_min, maxRadius=radius_max,
                )
                if circles is None:
                    continue
                best = None
                for local_x, local_y, radius in circles[0]:
                    cx, cy, radius = float(local_x + x0), float(local_y + y0), float(radius)
                    if cv2.pointPolygonTest(contour, (cx, cy), False) < 0:
                        continue
                    score = self._evaluate_circle(gray, hsv, mask, edge_distance, cx, cy, radius, scale)
                    if score is not None and (best is None or score > best.score):
                        best = Detection(color["key"], color["name"], (cx, cy),
                                         (2 * radius, 2 * radius), 0.0, score, tuple(color["bgr"]))
                if best is not None:
                    detections.append(best)

        # 不同颜色的边界可能略有重叠，对同一位置只保留形状评价更好的结果。
        kept = []
        for item in sorted(detections, key=lambda d: d.score, reverse=True):
            if any(np.hypot(item.center[0] - other.center[0], item.center[1] - other.center[1]) <
                   0.5 * min(item.axes[0], other.axes[0]) for other in kept):
                continue
            kept.append(item)
        return sorted(kept, key=lambda d: (d.color, d.center[0], d.center[1]))
