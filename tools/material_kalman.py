"""物料顶面常速度卡尔曼滤波。只为本帧检出的物料输出坐标。"""

from collections import Counter
from dataclasses import dataclass, replace
from math import dist, isfinite
from time import monotonic

import numpy as np


@dataclass(frozen=True)
class KalmanSettings:
    enabled: bool = True
    q: float = 0.08
    r: float = 1.0

    def __post_init__(self):
        if type(self.enabled) is not bool:
            raise ValueError("enabled 必须为 true 或 false")
        for name, v in (("Q", self.q), ("R", self.r)):
            if type(v) not in (int, float) or not isfinite(v) or not 1e-6 <= v <= 1e6:
                raise ValueError(f"{name} 必须是 0.000001 到 1000000 之间的数值")


class _Track:
    def __init__(self, item, number, now, r):
        self.number = number
        self.color = item.color
        self.diameter = max(item.axes)
        self.last_seen = now
        self.missed = 0
        # 两列分别为 u 和 v。两轴噪声独立且相等，共用 2×2 协方差。
        self.x = np.array([item.center, (0., 0.)], dtype=float)
        self.p = np.diag([r, 25.0])

    def predict(self, dt, q):
        # 时间单位为 1/30 秒，使 Q 在通常帧率下更容易手调。
        f = np.array([[1., dt], [0., 1.]])
        noise = q * np.array([[dt**3/3, dt**2/2], [dt**2/2, dt]])
        self.x = f @ self.x
        self.p = f @ self.p @ f.T + noise

    def correct(self, item, now, r):
        gain = self.p[:, 0] / (self.p[0, 0] + r)
        self.x += np.outer(gain, item.center - self.x[0])
        # Joseph 形式，保持协方差数值稳定。
        m = np.eye(2)
        m[:, 0] -= gain
        self.p = m @ self.p @ m.T + r * np.outer(gain, gain)
        self.last_seen = now
        self.missed = 0
        self.diameter = max(item.axes)


class CenterTracker:
    def __init__(self, settings=None):
        self.settings = settings or KalmanSettings()
        self.reset()

    def reset(self):
        self.tracks = []
        self.counts = Counter()
        self.time = None
        self.shape = None

    def configure(self, settings):
        if self.settings != settings:
            self.settings = settings
            self.reset()

    def update(self, objects, shape, timestamp=None, *, lead_ms=0):
        now = monotonic() if timestamp is None else float(timestamp)
        if not isfinite(now):
            raise ValueError("时间戳必须是以秒为单位的有限数值")
        if not self.settings.enabled:
            return [replace(o, raw_center=o.center, track_id=None) for o in objects]

        if self.shape != shape or (self.time is not None and now <= self.time):
            self.reset()
        dt = (now - self.time)*30.0 if self.time is not None else 0.0
        self.time, self.shape = now, shape
        self.tracks = [t for t in self.tracks if now - t.last_seen <= 0.18 and t.missed <= 3]
        candidates = []
        for k, t in enumerate(self.tracks):
            t.predict(dt, self.settings.q)
            t.missed += 1
            for j, obj in enumerate(objects):
                if obj.color != t.color:
                    continue
                # 限制同色目标的匹配距离，远处新出现的物料直接重新初始化。
                limit = min(90., max(18., 0.85 * max(t.diameter, max(obj.axes))))
                distance = dist(t.x[0], obj.center)
                if distance <= limit:
                    candidates.append((distance, k, j))

        matches = {}
        used = set()
        for _, k, j in sorted(candidates):
            if k not in used and j not in matches:
                used.add(k)
                matches[j] = self.tracks[k]

        result = []
        h, w = shape
        for j, obj in enumerate(objects):
            t = matches.get(j)
            if t is not None:
                t.correct(obj, now, self.settings.r)
                u, v = t.x[0]
                if not (0 <= u < w and 0 <= v < h):
                    self.tracks.remove(t)
                    t = None
            if t is None:
                self.counts[obj.color] += 1
                t = _Track(obj, self.counts[obj.color], now, self.settings.r)
                self.tracks.append(t)
            # 按未来的图像采集时刻外推，无本帧观测时不输出抓取目标。
            future = t.x[0] + t.x[1]*(lead_ms*.03)
            predicted = tuple(map(float, future)) if 0<=future[0]<w and 0<=future[1]<h else None
            result.append(replace(obj, predicted=predicted, center=tuple(map(float, t.x[0])),
                                  raw_center=obj.center, track_id=t.number))
        return result

