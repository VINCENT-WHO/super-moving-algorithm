"""相机实时预览窗口。拍照和录像保存相机原帧，窗口只负责显示。"""

from math import isfinite
from pathlib import Path
import sys
from time import monotonic
import tkinter as tk
from tkinter import ttk

import cv2
from PIL import Image, ImageDraw, ImageTk

from camera_preview_media import VideoRecording, save_photo


TOOLS_DIR = Path(__file__).resolve().parent
PHOTO_DIR = TOOLS_DIR / "calibration_photos"
VIDEO_DIR = TOOLS_DIR / "recognition_videos"
MEDIA_ERRORS = (OSError, RuntimeError, ValueError, cv2.error)


def make_icon(kind, color="#20262d"):
    """用图形绘制按钮图标，避免系统字体缺少 emoji。"""
    image = Image.new("RGBA", (48, 48))
    draw = ImageDraw.Draw(image)
    if kind == "photo":
        draw.rounded_rectangle((5, 15, 43, 37), radius=4, outline=color, width=3)
        draw.line([(14, 15), (18, 10), (30, 10), (34, 15)], fill=color, width=3)
        draw.ellipse((18, 20, 30, 32), outline=color, width=3)
    elif kind == "video":
        draw.rounded_rectangle((5, 13, 29, 35), radius=4, outline=color, width=3)
        draw.line([(29, 20), (42, 14), (42, 34), (29, 28)], fill=color, width=3)
    else:
        draw.rounded_rectangle((12, 12, 36, 36), radius=3, fill=color)
    return ImageTk.PhotoImage(image.resize((24, 24), Image.Resampling.LANCZOS))


class CameraPreview:
    def __init__(self, root, capture, first_frame, read_frame):
        self.root = root
        self.capture = capture
        self.frame = first_frame
        self.read_frame = read_frame
        self.recording = None
        self.record_started = 0.0
        self.timer = None
        self.preview_image = None

        height, width = first_frame.shape[:2]
        reported_fps = capture.get(cv2.CAP_PROP_FPS)
        # 有些相机不报告帧率。录像用单调时钟维持正常播放速度。
        self.fps = reported_fps if isfinite(reported_fps) and 1 <= reported_fps <= 120 else 30.0
        root.title("摄像头实时预览")
        root.geometry("800x650")
        root.minsize(420, 320)
        root.protocol("WM_DELETE_WINDOW", self.close)
        root.bind("<Escape>", lambda _event: self.close())
        root.bind("<KeyPress>", self.on_key)

        toolbar = ttk.Frame(root, padding=(10, 6))
        toolbar.pack(side="top", fill="x")
        ttk.Label(toolbar, text=f"{width} × {height}").pack(side="left")
        self.photo_icon = make_icon("photo")
        self.video_icon = make_icon("video")
        self.stop_icon = make_icon("stop", "#bb3030")
        self.video_button = ttk.Button(
            toolbar, text="录像", image=self.video_icon, compound="left", command=self.toggle_recording
        )
        self.video_button.pack(side="right")
        self.photo_button = ttk.Button(
            toolbar, text="拍照", image=self.photo_icon, compound="left", command=self.take_photo
        )
        self.photo_button.pack(side="right", padx=(0, 6))

        self.record_label = tk.Label(root, fg="#bb3030", anchor="e", width=12)
        self.status = ttk.Label(root, text="P 拍照 · R 录像 · Q 或 Esc 退出", anchor="w")
        footer = ttk.Frame(root, padding=(10, 6))
        footer.pack(side="bottom", fill="x")
        self.record_label.pack(in_=footer, side="right")
        self.status.pack(in_=footer, side="left", fill="x", expand=True)

        self.canvas = tk.Canvas(root, background="#15181b", highlightthickness=0)
        self.canvas.pack(fill="both", expand=True)
        self.canvas_image = self.canvas.create_image(0, 0)
        self.timer = root.after(1, self.update_frame)

    def on_key(self, event):
        key = event.char.lower()
        if key == "q":
            self.close()
        elif key == "p" and not self.photo_button.instate(["disabled"]):
            self.take_photo()
        elif key == "r" and not self.video_button.instate(["disabled"]):
            self.toggle_recording()

    def show_status(self, message, *, error=False):
        self.status.configure(text=message, foreground="#a61919" if error else "")
        print(message, file=sys.stderr if error else sys.stdout, flush=True)

    def take_photo(self):
        try:
            path = save_photo(self.frame, PHOTO_DIR)
            self.show_status(f"已拍照 · {path.name}")
        except MEDIA_ERRORS as error:
            self.show_status(f"拍照失败 · {error}", error=True)

    def toggle_recording(self):
        if self.recording is not None:
            self.stop_recording()
            return
        try:
            self.record_started = monotonic()
            self.recording = VideoRecording(VIDEO_DIR, self.frame, self.fps, now=self.record_started)
        except MEDIA_ERRORS as error:
            self.show_status(f"无法开始录像 · {error}", error=True)
            return
        self.video_button.configure(text="停止", image=self.stop_icon)
        self.record_label.configure(text="● 00:00")
        self.show_status("正在录像。再次点击右上角按钮即可结束。")

    def stop_recording(self):
        if self.recording is None:
            return
        recording, self.recording = self.recording, None
        self.video_button.configure(text="录像", image=self.video_icon)
        self.record_label.configure(text="")
        try:
            path = recording.close(now=monotonic())
            self.show_status(f"录像已保存 · {path.name}")
        except MEDIA_ERRORS as error:
            self.show_status(f"录像保存失败 · {error}", error=True)

    def show_frame(self):
        # 缩放仅用于窗口显示。保存始终读取 self.frame 的完整原帧。
        height, width = self.frame.shape[:2]
        area_width, area_height = self.canvas.winfo_width(), self.canvas.winfo_height()
        scale = min(area_width / width, area_height / height)
        size = max(1, round(width * scale)), max(1, round(height * scale))
        display = self.frame
        if size != (width, height):
            interpolation = cv2.INTER_AREA if scale < 1 else cv2.INTER_LINEAR
            display = cv2.resize(display, size, interpolation=interpolation)
        rgb = cv2.cvtColor(display, cv2.COLOR_BGR2RGB)
        self.preview_image = ImageTk.PhotoImage(Image.fromarray(rgb))
        self.canvas.itemconfigure(self.canvas_image, image=self.preview_image)
        self.canvas.coords(self.canvas_image, area_width / 2, area_height / 2)

    def update_frame(self):
        self.timer = None
        try:
            self.frame = self.read_frame(self.capture)
        except (RuntimeError, cv2.error) as error:
            self.stop_recording()
            self.photo_button.state(["disabled"])
            self.video_button.state(["disabled"])
            self.show_status(f"预览已停止 · {error}", error=True)
            return
        if self.recording is not None:
            now = monotonic()
            try:
                self.recording.add_frame(self.frame, now=now)
                minutes, seconds = divmod(int(now - self.record_started), 60)
                self.record_label.configure(text=f"● {minutes:02d}:{seconds:02d}")
            except MEDIA_ERRORS as error:
                self.stop_recording()
                self.show_status(f"录像中断 · {error}", error=True)
        self.show_frame()
        self.timer = self.root.after(1, self.update_frame)

    def close(self):
        if self.timer is not None:
            self.root.after_cancel(self.timer)
        self.stop_recording()
        self.root.destroy()


def run_preview(capture, first_frame, read_frame):
    """运行窗口。相机仍由命令行入口负责打开与释放。"""
    try:
        root = tk.Tk()
    except tk.TclError as error:
        raise RuntimeError(f"无法打开预览窗口。请在图形桌面运行：{error}") from error
    window = CameraPreview(root, capture, first_frame, read_frame)
    try:
        root.mainloop()
    finally:
        window.stop_recording()
