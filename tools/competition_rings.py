"""从同心环的径向明暗变化验圈，独立读取内圈数字。坐标均在传入的图像内。"""
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
import os
import math

import cv2
import numpy as np

THETA = np.linspace(0, 2*np.pi, 96, endpoint=False, dtype=np.float32)
RADII = np.linspace(0.25, 2.4, 172, dtype=np.float32)[:,None]


@dataclass(frozen=True)
class Ring:
    center: tuple
    axes: tuple
    angle: float
    digit: int | None
    score: float
    bands: int


def _unit(binary):
    points = cv2.findNonZero(binary)
    if points is None:
        return np.zeros(32*32,np.float32)
    (x,y), r = cv2.minEnclosingCircle(points)
    scale = 13/max(1,r)
    mat = np.float32([[scale,0,15.5-x*scale],[0,scale,15.5-y*scale]])
    v = cv2.warpAffine(binary, mat, (32,32)).astype(np.float32)
    v = cv2.GaussianBlur(v,(5,5),1.1).ravel()
    return v/max(1.,float(np.linalg.norm(v)))


def _local_glyphs(digit):
    # 可选系统字形只在本机渲染；未安装的字体跳过。
    from PIL import Image, ImageDraw, ImageFont
    fonts = Path(os.environ.get("WINDIR","C:/Windows"))/"Fonts"
    paths = [fonts/name for name in ("arial.ttf","arialbd.ttf","msyh.ttc","simsun.ttc",
                                     "simhei.ttf","calibri.ttf","times.ttf")]
    paths.extend(Path("/usr/share/fonts/truetype")/name for name in (
        "dejavu/DejaVuSans.ttf","dejavu/DejaVuSerif.ttf",
        "liberation2/LiberationSans-Regular.ttf","liberation2/LiberationSerif-Regular.ttf"))
    for path in paths:
        if not path.is_file():
            continue
        try:
            font = ImageFont.truetype(str(path),76)
        except OSError:
            continue
        glyph = Image.new("L",(104,104))
        ImageDraw.Draw(glyph).text((52,51),digit,fill=255,anchor="mm",font=font)
        yield np.asarray(glyph)


@lru_cache(maxsize=1)
def _digits():
    bank = []
    for digit in "123":
        row = []
        for font in (cv2.FONT_HERSHEY_SIMPLEX,cv2.FONT_HERSHEY_DUPLEX,
                     cv2.FONT_HERSHEY_PLAIN,cv2.FONT_HERSHEY_COMPLEX):
            for thick in (3,6,9):
                img = np.zeros((104,104), np.uint8)
                scale = 56 / cv2.getTextSize(digit,font,1,1)[0][1]
                (w,h),_ = cv2.getTextSize(digit,font,scale,thick)
                cv2.putText(img,digit,(52-w//2,52+h//2),font,scale,255,thick,cv2.LINE_AA)
                for angle in range(0,360,10):
                    row.append(_unit(cv2.warpAffine(img,cv2.getRotationMatrix2D((52,52),angle,1),(104,104))))
        for img in _local_glyphs(digit):
            for angle in range(0,360,10):
                row.append(_unit(cv2.warpAffine(img,cv2.getRotationMatrix2D((52,52),angle,1),(104,104))))
        bank.append(row)
    return np.array(bank, np.float32)


def _digit(patch):
    y,x = np.ogrid[-48:49,-48:49]
    disk = x*x+y*y <= 44**2
    dark,light = np.percentile(patch[disk],[4,80])
    if light-dark < 26:
        return None,0.
    mask = np.uint8((patch < (dark+light)*.5) & disk)*255
    # 去掉图纸中的细尺寸线，同时保留数字主笔画。
    cleaned = cv2.morphologyEx(mask,cv2.MORPH_OPEN,cv2.getStructuringElement(cv2.MORPH_ELLIPSE,(5,5)))
    options = [_classify(mask)]
    if np.count_nonzero(cleaned) > .45*np.count_nonzero(mask):
        options.append(_classify(cleaned))
    if len({d for d,s in options if d and s>=.79})>1:
        return None,0.
    return max(options,key=lambda v:(v[0] is not None,v[1]))


def _classify(mask):
    num, labels, stats, centers = cv2.connectedComponentsWithStats(mask)
    if num <= 1:
        return None,0.
    j = stats[1:,4].argmax()+1
    x,y,w,h,area = stats[j]
    if not 170 <= area <= 2800 or max(w,h)<24 or math.dist(centers[j],(48,48))>18:
        return None,0.
    glyph = np.uint8(labels == j)*255
    scores = np.einsum('ijk,k->ij',_digits(),_unit(glyph)).max(axis=1)
    first,second = scores.argsort()[::-1][:2]
    score = float(scores[first])
    if score < .72 or score-scores[second] < .045:
        return None,score
    return int(first+1),score


def _inspect(gray, ellipse):
    (x,y),(w,h),angle = ellipse
    a = np.deg2rad(angle)
    axes = np.float32([[np.cos(a)*w/2,-np.sin(a)*h/2],[np.sin(a)*w/2,np.cos(a)*h/2]])
    dx,dy = axes @ np.array([np.cos(THETA),np.sin(THETA)])
    values = cv2.remap(gray, x+dx*RADII, y+dy*RADII,cv2.INTER_LINEAR,
                       borderMode=cv2.BORDER_CONSTANT,borderValue=250)
    # 同一半径超过半圈都有墨迹，才能计作环带；排除数字、文字和局部遮挡。
    profile = np.median(values,axis=1)
    dark,light = np.percentile(profile,[5,85])
    if light-dark < 26:
        return
    ink = profile < (light+dark)/2
    edges = np.flatnonzero(np.diff(np.r_[False,ink,False].astype(int))).reshape(-1,2)
    bands = [(RADII[i,0],RADII[j-1,0]) for i,j in edges if i>0 and j<len(ink)]
    # 在原候选边界附近找连续的细黑环，避开场外边框。
    near = [idx for idx,(l,r) in enumerate(bands) if l<=1.095 and r>=.905]
    if not near:
        return
    lo = hi = near[0]
    while lo and bands[lo][0] / bands[lo-1][1] < 1.28:
        lo -= 1
    while hi+1<len(bands) and bands[hi+1][0] / bands[hi][1] < 1.28:
        hi += 1
    n = hi-lo+1
    inner,outer = bands[lo][0],bands[hi][1]
    if n < 3 or not .39 < inner/outer < .81:
        return
    # 校正椭圆投影。取内圈圆盘识别数字，均匀采样全部方向。
    m = axes*(inner/48)
    transform = np.column_stack([m,np.float32([x,y])-m@[48.,48.]])
    patch = cv2.warpAffine(gray,transform,(97,97),flags=cv2.INTER_LINEAR|cv2.WARP_INVERSE_MAP)
    digit,score = _digit(patch)
    return Ring((x,y),(float(w*outer),float(h*outer)),angle,digit,score,n)


def find_rings(image):
    gray = cv2.cvtColor(image,cv2.COLOR_BGR2GRAY)
    height,width = gray.shape
    masks = (cv2.threshold(gray,0,255,cv2.THRESH_BINARY_INV|cv2.THRESH_OTSU)[1],
             cv2.adaptiveThreshold(gray,255,cv2.ADAPTIVE_THRESH_GAUSSIAN_C,cv2.THRESH_BINARY_INV,31,8))
    solid = cv2.morphologyEx(masks[0],cv2.MORPH_CLOSE,cv2.getStructuringElement(cv2.MORPH_ELLIPSE,(7,7)))
    solid = cv2.morphologyEx(solid,cv2.MORPH_OPEN,cv2.getStructuringElement(cv2.MORPH_ELLIPSE,(9,9)))
    masks += (solid,)
    candidates = []
    for mask in masks:
        contours,_ = cv2.findContours(mask,cv2.RETR_LIST,cv2.CHAIN_APPROX_NONE)
        for c in contours:
            if len(c)<65 or cv2.contourArea(c)<530:
                continue
            (x,y),(w,h),t = e = cv2.fitEllipse(c)
            if min(w,h)<26 or min(w,h)<.56*max(w,h) or max(w,h)>max(height,width):
                continue
            if abs(cv2.contourArea(c)/(w*h*math.pi/4)-1)>.085:
                continue
            if any(math.dist((x,y),r.center)<.09*max(r.axes) and r.digit and r.bands>=5 for r in candidates):
                continue
            ring = _inspect(gray,e)
            if ring:
                candidates.append(ring)
    result = []
    for r in sorted(candidates,key=lambda a:(a.digit is not None,min(a.bands,6),a.score),reverse=True):
        if not any(math.dist(r.center,p.center)<.38*max(r.axes) for p in result):
            result.append(r)
    return sorted(result,key=lambda r:r.center)
