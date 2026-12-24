"""相机原帧 → 正向全图 → ROI → 观测与对准。所有公开像素均基于正向全图。"""
from dataclasses import dataclass, replace
import json
import math
from pathlib import Path
from time import monotonic

import cv2
import numpy as np

from competition_rings import find_rings
from competition_task import QRScanner

CONFIG = Path(__file__).with_name("competition.json")


def load_settings(path=CONFIG):
    cfg = json.loads(Path(path).read_text("utf-8-sig"))
    geometry((480,640),cfg)
    if not (0<=cfg["lead_ms"]<=180 and 0<cfg["max_gap_s"]<=1
            and cfg["stable_frames"]>=2 and 0<cfg["tolerance_px"]<=30
            and 0<cfg["min_conf"]<=1 and 0<cfg["min_digit_score"]<=1
            and cfg["context_px"]>=0 and type(cfg["rotate_180"]) is bool):
        raise ValueError("检查 competition.json 的时间、阈值与方向")
    return cfg


def orient(raw,cfg):
    return cv2.rotate(raw,cv2.ROTATE_180) if cfg["rotate_180"] else raw


def geometry(shape,cfg):
    h,w = shape[:2]
    l,t,r,b = cfg["roi"]
    u,v = cfg["offset_px"]
    center = (w/2+u,h/2+v)
    if not (0<=l<r<=1 and 0<=t<b<=1 and l*w<=center[0]<r*w and t*h<=center[1]<b*h):
        raise ValueError("ROI 需位于正向画面内且包含伺服点")
    return (round(l*w),round(t*h),round(r*w),round(b*h)),center


def in_rect(p,rect):
    x,y,r,b = rect
    return x<=p[0]<r and y<=p[1]<b


def materials(detector,image,cfg,now):
    h,w = image.shape[:2]
    (l,t,r,b),_ = geometry(image.shape,cfg)
    margin = cfg["context_px"]
    x,y = max(0,l-margin),max(0,t-margin)
    crop = image[y:min(h,b+margin),x:min(w,r+margin)]
    # 只缩小实际推理区域，保留边界上下文，避免小 ROI 被放大到 640。
    size = min(640,max(160,math.ceil(max(crop.shape[:2])/32)*32))
    observed = []
    for obj in detector.detect_raw(crop,imgsz=size):
        u,v = obj.center
        center = (u+x,v+y)
        if in_rect(center,(l,t,r,b)):
            observed.append(replace(obj,center=center))
    return detector.tracker.update(observed,(h,w),now,lead_ms=cfg["lead_ms"])


@dataclass(frozen=True)
class Alignment:
    measured: tuple
    filtered: tuple
    future: tuple | None
    error: tuple
    stable: int
    ready: bool
    identity: tuple


class Aligner:
    def __init__(self,cfg):
        self.cfg = cfg
        self.reset()

    def reset(self):
        self.last = self.at = None
        self.count = 0

    def update(self,items,goal,shape,now):
        cfg = self.cfg
        roi,aim = geometry(shape,cfg)
        is_ring = type(goal) is int
        viable = []
        for item in items:
            if is_ring:
                if item.digit != goal or item.score < cfg["min_digit_score"]:
                    continue
                point = item.center
            else:
                if item.color != goal or item.score < cfg["min_conf"]:
                    continue
                point = item.raw_center or item.center
            if not in_rect(point,roi):
                continue
            # 边界截断的顶面仍可显示，但不用于对准。
            if not is_ring:
                rad = max(item.axes)/2
                h,w = shape[:2]
                l,t,r,b = roi
                pad = cfg["context_px"]
                if min(point[0]-max(0,l-pad),point[1]-max(0,t-pad),
                       min(w,r+pad)-point[0],min(h,b+pad)-point[1]) <= rad:
                    continue
            viable.append(item)
        if len(viable)!=1:
            self.reset()
            return None
        obj = viable[0]
        identity = (goal,None if is_ring else obj.track_id)
        measured = obj.center if is_ring else obj.raw_center or obj.center
        future = obj.center if is_ring else obj.predicted
        if not is_ring and obj.track_id is None:
            future = obj.center
        if (not self.last or self.last.identity != identity or not 0 < now-self.at <= cfg["max_gap_s"]
                or math.dist(measured,self.last.measured) > cfg["tolerance_px"]):
            self.count = 0
        good = future is not None and all(math.dist(p,aim)<=cfg["tolerance_px"]
                                           for p in (measured,obj.center,future))
        self.count = self.count+1 if good else 0
        error = tuple(a-b for a,b in zip(future or obj.center,aim))
        self.last = Alignment(measured,obj.center,future,error,self.count,
                              self.count>=cfg["stable_frames"],identity)
        self.at = now
        return self.last


@dataclass
class Result:
    image: np.ndarray
    items: list
    alignment: Alignment | None
    code: str
    message: str
    stamp: float
    context: tuple


class Vision:
    """单个串行推理线程持有。模式、目标或站点切换时重置历史。"""
    def __init__(self,cfg=None):
        self.cfg = load_settings() if cfg is None else cfg
        self.qr = QRScanner()
        self.model = None
        self.align = Aligner(self.cfg)
        self.key = None

    def reset(self):
        self.key = None
        self.qr.reset()
        self.align.reset()
        if self.model:
            self.model.tracker.reset()

    def process(self,raw,mode,goal=None,stamp=None,station_id=0):
        now = monotonic() if stamp is None else stamp
        frame = orient(raw,self.cfg)
        key = (mode,goal,station_id,frame.shape,tuple(self.cfg["roi"]),tuple(self.cfg["offset_px"]))
        if self.key != key:
            self.reset()
            self.key = key
        if mode=="qr":
            code,corners = self.qr.scan(frame)
            if corners is not None:
                cv2.polylines(frame,[np.int32(corners).reshape(-1,2)],True,(90,230,30),2)
            return Result(frame,[],None,code,self.qr.error or self.qr.candidate,now,key[:3])
        if mode=="ring":
            items = find_rings(frame)
        elif mode in ("material","stack"):
            if self.model is None:
                from material_yolo import YoloMaterialDetector
                self.model = YoloMaterialDetector()
                import torch
                torch.set_num_threads(4)
            items = materials(self.model,frame,self.cfg,now)
        else:
            raise ValueError(mode)
        match = self.align.update(items,goal,frame.shape,now) if goal else None
        return Result(frame,items,match,"","",now,key[:3])


def calibrate(origin,after_yaw,after_x,yaw_deg,x_turns):
    """分别从同一姿态出发，测两次正向微动的像素差。单位 px/度、px/圈。"""
    if not yaw_deg or not x_turns:
        raise ValueError("标定步长不能为零")
    j = (np.array([after_yaw,after_x],float)-origin).T/[yaw_deg,x_turns]
    if not np.isfinite(j).all() or np.linalg.cond(j)>100:
        raise ValueError("两个方向的像素变化过小或接近平行，重新测量")
    return j.tolist()


def servo_step(alignment,jacobian,limits,gain=.6):
    """仅返回单次相对修正建议。执行后等待到位，重新观测。"""
    if not alignment or alignment.ready or jacobian is None:
        return None
    j = np.asarray(jacobian,float)
    bounds = np.asarray(limits,float)
    if (j.shape!=(2,2) or bounds.shape!=(2,) or not np.isfinite(bounds).all()
            or not np.isfinite(j).all() or np.linalg.cond(j)>100 or not 0<gain<=1 or min(bounds)<=0):
        raise ValueError("无效的雅可比矩阵、步长限制或增益")
    delta = np.linalg.solve(j,-gain*np.array(alignment.error))
    return tuple(map(float,delta/max(1.,max(abs(delta)/bounds))))
