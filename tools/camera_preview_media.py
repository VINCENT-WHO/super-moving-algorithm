"""保存预览工具的原始画面，供棋盘格标定和识别算法调试。"""

from datetime import datetime
from math import ceil, isfinite
from pathlib import Path

import cv2


def _timestamp() -> str:
    return datetime.now().strftime("%Y%m%d_%H%M%S_%f")


def save_photo(frame, directory: Path) -> Path:
    """用无损 PNG 保存原始 BGR 画面，保留所有像素和分辨率。"""
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"photo_{_timestamp()}.png"
    ok, encoded = cv2.imencode(".png", frame)
    if not ok:
        raise RuntimeError("照片编码失败。")
    # 分开编码和写文件，使 Windows 下含中文的路径也能保存。
    file = path.open("xb")
    try:
        with file:
            file.write(encoded.tobytes())
    except OSError:
        path.unlink(missing_ok=True)
        raise
    return path


def _open_writer(directory: Path, size: tuple[int, int], fps: float):
    """优先使用 MP4，当前 OpenCV 无法写入时尝试 MJPG AVI。"""
    directory.mkdir(parents=True, exist_ok=True)
    stamp = _timestamp()
    for suffix, codec in ((".mp4", "mp4v"), (".avi", "MJPG")):
        path = directory / f"video_{stamp}{suffix}"
        path.touch(exist_ok=False)
        writer = None
        keep = False
        try:
            writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*codec), fps, size)
            if writer.isOpened():
                keep = True
                return path, writer
        except cv2.error:
            pass
        finally:
            if not keep:
                if writer is not None:
                    writer.release()
                path.unlink(missing_ok=True)
    raise RuntimeError("无法创建 MP4 或 AVI 录像，请检查当前 OpenCV 的视频编码支持。")


class VideoRecording:
    """按固定帧率记录相机帧，结束时关闭文件并写完视频索引。"""

    def __init__(self, directory: Path, frame, fps: float, *, now: float):
        if not isfinite(fps) or not 1 <= fps <= 240:
            raise ValueError("录像帧率应在 1 到 240 FPS 之间。")

        self._height, self._width = frame.shape[:2]
        self._fps = fps
        self._start = now
        self._timeline_frames = 1
        self._frame = self._prepare_frame(frame)
        size = self._width + self._width % 2, self._height + self._height % 2
        self.path, self._writer = _open_writer(directory, size, fps)
        try:
            self._writer.write(self._frame)
        except (OSError, cv2.error):
            self._writer.release()
            self.path.unlink(missing_ok=True)
            raise

    def _prepare_frame(self, frame):
        if frame.shape != (self._height, self._width, 3) or frame.dtype != "uint8":
            raise ValueError("录像要求分辨率固定的 8 位 BGR 画面。")
        # 常见视频编码器按偶数尺寸编码。只在右边或底边补一行像素，避免丢失画面。
        bottom = self._height % 2
        right = self._width % 2
        if bottom or right:
            return cv2.copyMakeBorder(frame, 0, bottom, 0, right, cv2.BORDER_CONSTANT)
        return frame.copy()

    def _write_until(self, now: float) -> None:
        # 以实际录制时长决定采样数量。短时掉帧时重复上一帧，避免视频加速。
        frame_count = max(1, ceil((now - self._start) * self._fps))
        due = frame_count - self._timeline_frames
        if due <= 0:
            return
        # 休眠等长时间停顿最多补 2 秒，避免恢复窗口后一次写入大量重复帧。
        for _ in range(min(due, ceil(2 * self._fps))):
            self._writer.write(self._frame)
        self._timeline_frames = frame_count

    def add_frame(self, frame, *, now: float) -> None:
        """接收最新相机帧。now 和构造函数一样使用单调时钟的秒数。"""
        if self._writer is None:
            raise RuntimeError("录像已结束。")
        next_frame = self._prepare_frame(frame)
        self._write_until(now)
        self._frame = next_frame

    def close(self, *, now: float) -> Path:
        """结束录像。重复调用时返回同一个文件路径。"""
        if self._writer is not None:
            try:
                self._write_until(now)
            finally:
                writer = self._writer
                self._writer = None
                writer.release()
        if self.path.stat().st_size == 0:
            self.path.unlink()
            raise RuntimeError("录像保存失败，编码器未写入视频数据。")
        return self.path
