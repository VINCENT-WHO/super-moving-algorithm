"""实时显示彩色物料顶面及圆心。图像处理在工作线程运行，窗口负责显示和切换来源。"""

import argparse
from collections import Counter, deque
from dataclasses import dataclass
from pathlib import Path
from queue import Empty, Full, Queue
import sys
from threading import Event, Thread
from time import monotonic
import tkinter as tk
from tkinter import filedialog, ttk

import cv2
from cv2_enumerate_cameras import enumerate_cameras
from PIL import Image, ImageTk

from material_detector import MaterialDetector, load_config


DEFAULT_CONFIG = Path(__file__).with_name("material_detection.json")


@dataclass
class Source:
    value: int | str
    backend: int
    title: str
    is_video: bool = False


@dataclass
class FrameResult:
    frame: object
    detections: list
    elapsed_ms: float
    index: int
    message: str = ""
    failed: bool = False


class RecognitionWorker(Thread):
    """摄像头由本线程单独持有。队列只保留最新结果，避免窗口越看越延迟。"""

    def __init__(self, source, config, detector_type=MaterialDetector):
        super().__init__(daemon=True)
        self.source = source
        self.config = config
        self.detector_type = detector_type
        self.kalman = config.get("kalman")
        self.stop_event = Event()
        self.results = Queue(maxsize=1)

    def publish(self, result):
        try:
            self.results.put_nowait(result)
        except Full:
            try:
                self.results.get_nowait()
            except Empty:
                pass
            self.results.put_nowait(result)

    def run(self):
        capture = None
        latest = None
        try:
            detector = self.detector_type(self.config)
            if self.kalman is not None:
                from competition_vision import load_settings, materials, orient, geometry
                settings_view = load_settings()
            if self.stop_event.is_set():
                return
            capture = cv2.VideoCapture(self.source.value, self.source.backend)
            if not capture.isOpened():
                raise RuntimeError("无法打开所选来源。请检查设备连接或占用情况。")
            if not self.source.is_video and self.detector_type is not MaterialDetector:
                capture.set(cv2.CAP_PROP_FRAME_WIDTH, 640)
                capture.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)
                capture.set(cv2.CAP_PROP_BUFFERSIZE, 1)
            reported_fps = capture.get(cv2.CAP_PROP_FPS)
            fps = reported_fps if 1 <= reported_fps <= 240 else 30.0
            started = monotonic()
            frame_index = 0
            while not self.stop_event.is_set():
                ok, frame = capture.read()
                if not ok or frame is None or frame.size == 0:
                    if self.source.is_video and latest is not None:
                        latest.message = "视频播放结束。可重新打开视频，或切换摄像头。"
                        self.publish(latest)
                        break
                    raise RuntimeError("没有读到画面。请检查摄像头连接或视频文件。")
                tick = monotonic()
                settings = self.kalman  # 主线程只替换不可变设置，跟踪器始终在识别线程更新。
                if settings is None:
                    detections = detector.detect(frame)
                else:
                    detector.tracker.configure(settings)
                    timestamp = frame_index / fps if self.source.is_video else tick
                    frame = orient(frame,settings_view)
                    detections = materials(detector,frame,settings_view,timestamp)
                    (l,t,r,b),aim = geometry(frame.shape,settings_view)
                    cv2.rectangle(frame,(l,t),(r-1,b-1),(220,205,70),1)
                    cv2.drawMarker(frame,tuple(map(round,aim)),(255,255,255),cv2.MARKER_CROSS,21,2)
                    for item in detections:
                        if item.predicted:
                            cv2.drawMarker(frame,tuple(map(round,item.predicted)),(255,60,235),cv2.MARKER_DIAMOND,12,2)
                latest = FrameResult(frame, detections, (monotonic() - tick) * 1000, frame_index)
                self.publish(latest)
                frame_index += 1
                # 文件按原视频时间播放，慢于实时处理时自然减速，保持每帧都经过检测。
                if self.source.is_video:
                    self.stop_event.wait(max(0, started + frame_index / fps - monotonic()))
        except Exception as error:
            # 错误结果清空目标列表，避免把上一帧坐标误认为仍在实时更新。
            self.publish(FrameResult(None, [], 0, 0, str(error), True))
        finally:
            if capture is not None:
                capture.release()


class MaterialViewer:
    def __init__(self, root, config_path, initial_index=None, initial_video=None, *, yolo=False):
        self.root = root
        self.config_path = Path(config_path)
        self.yolo = yolo
        self.detector_type, self.load_config = MaterialDetector, load_config
        if yolo:
            from material_yolo import YoloMaterialDetector, load_config as load_yolo_config
            self.detector_type, self.load_config = YoloMaterialDetector, load_yolo_config
        self.config = self.load_config(self.config_path)
        self.frame_times = deque(maxlen=30)
        self.backend = cv2.CAP_DSHOW if sys.platform == "win32" else cv2.CAP_V4L2
        self.cameras = []
        self.worker = None
        self.pending_source = None
        self.last_result = None
        self.photo = None
        self.closing = False
        self.close_started = 0.0

        root.title("六色物料顶面识别 · YOLO11n-seg" if yolo else "物料顶面圆心识别")
        root.geometry("1160x720" if yolo else "1080x720")
        root.minsize(*((940, 530) if yolo else (760, 450)))
        root.protocol("WM_DELETE_WINDOW", self.close)
        root.bind("<Escape>", lambda _event: self.close())
        root.bind("<KeyPress-q>", lambda _event: self.close())

        toolbar = ttk.Frame(root, padding=10)
        toolbar.pack(fill="x")
        ttk.Label(toolbar, text="摄像头").pack(side="left")
        self.camera_choice = ttk.Combobox(toolbar, state="readonly", width=30)
        self.camera_choice.pack(side="left", padx=8)
        ttk.Button(toolbar, text="打开摄像头", command=self.open_camera).pack(side="left")
        ttk.Button(toolbar, text="刷新设备", command=self.refresh_cameras).pack(side="left", padx=6)
        ttk.Button(toolbar, text="打开视频", command=self.open_video).pack(side="left", padx=6)
        ttk.Button(toolbar, text="重载参数", command=self.reload_config).pack(side="right")

        if yolo:
            self.build_filter_controls(root)

        self.status = ttk.Label(root, padding=(10, 6), text="请选择摄像头或视频。", anchor="w")
        self.status.pack(side="bottom", fill="x")
        body = ttk.Frame(root, padding=(10, 0, 10, 8))
        body.pack(fill="both", expand=True)
        body.columnconfigure(0, weight=1)
        body.rowconfigure(0, weight=1)
        self.canvas = tk.Canvas(body, background="#181b20", highlightthickness=0)
        self.canvas.grid(row=0, column=0, sticky="nsew", padx=(0, 10))
        self.canvas.bind("<Configure>", lambda _event: self.draw_result())
        panel = ttk.Frame(body, width=240)
        panel.grid(row=0, column=1, sticky="ns")
        ttk.Label(panel, text="当前圆心坐标", font=("Microsoft YaHei UI", 12, "bold")).pack(anchor="w", pady=(6, 4))
        ttk.Label(panel, text="原图像素 · 左上角为 (0, 0)").pack(anchor="w", pady=(0, 8))
        table_box = ttk.Frame(panel)
        table_box.pack(fill="both", expand=True)
        columns = [("target", "目标", 92), ("u", "u / px", 66), ("v", "v / px", 66)]
        if yolo:
            columns.extend([("conf", "置信度", 68), ("raw", "原始 (u, v)", 124)])
        self.table = ttk.Treeview(table_box, columns=[x[0] for x in columns], show="headings", height=14)
        for key, title, width in columns:
            self.table.heading(key, text=title)
            self.table.column(key, width=width, minwidth=55, stretch=False, anchor="center")
        self.table.pack(side="left", fill="both", expand=True)
        scrollbar = ttk.Scrollbar(table_box, orient="vertical", command=self.table.yview)
        scrollbar.pack(side="right", fill="y")
        self.table.configure(yscrollcommand=scrollbar.set)
        self.count_label = ttk.Label(panel, text="0 个目标")
        self.count_label.pack(anchor="w", pady=(8, 0))
        hint = "正向图 · 橙圈实测，紫菱形预测" if yolo else "编号按本帧排列"
        ttk.Label(panel, text=hint + "\n关闭窗口或按 Esc / Q 退出").pack(anchor="w", pady=(8, 0))

        if yolo:
            ttk.Label(panel, text="YOLO11n-seg   ·   CPU", foreground="#176c68").pack(anchor="w", pady=(6, 0))
            self.set_status("请选择夹爪摄像头，或点击「打开视频」回放。")
        self.refresh_cameras()
        if initial_video is not None:
            self.open_video(initial_video)
        elif initial_index is not None:
            matches = [i for i, camera in enumerate(self.cameras) if camera.index == initial_index]
            if matches:
                self.camera_choice.current(matches[0])
                self.open_camera()
            else:
                self.set_status("指定的摄像头编号不存在，请刷新设备后重新选择。", True)
        else:
            matches = [i for i, camera in enumerate(self.cameras) if camera.name == "USB Camera"]
            if len(matches) == 1:
                self.camera_choice.current(matches[0])
                self.open_camera()
        if yolo and self.worker is None:
            self.draw_result()
        root.after(25, self.poll_results)

    def build_filter_controls(self, root):
        bar = ttk.Frame(root, padding=(10, 0, 10, 9))
        bar.pack(fill="x")
        self.filter_enabled = tk.BooleanVar()
        self.q_text, self.r_text = tk.StringVar(), tk.StringVar()
        self.sync_filter_fields()
        ttk.Checkbutton(bar, text="卡尔曼滤波", variable=self.filter_enabled,
                        command=self.apply_filter).pack(side="left")
        for label, variable, step in (("Q  过程噪声", self.q_text, 0.01),
                                      ("R  测量噪声", self.r_text, 0.1)):
            ttk.Label(bar, text=label).pack(side="left", padx=(12, 4))
            entry = ttk.Spinbox(bar, from_=0.000001, to=1000000, increment=step,
                                textvariable=variable, width=9, command=self.apply_filter)
            entry.pack(side="left")
            entry.bind("<Return>", lambda _e: self.apply_filter())
        ttk.Button(bar, text="应用", width=7, command=self.apply_filter).pack(side="left", padx=6)
        ttk.Button(bar, text="保存参数", command=lambda: self.apply_filter(save=True)).pack(side="left")
        self.filter_note = ttk.Label(bar, text="↑ Q 跟随更快    ↑ R 更平稳", foreground="#176c68")
        self.filter_note.pack(side="left", padx=(10, 0))

    def sync_filter_fields(self):
        settings = self.config["kalman"]
        self.filter_enabled.set(settings.enabled)
        self.q_text.set(str(settings.q))
        self.r_text.set(str(settings.r))

    def apply_filter(self, save=False):
        from material_kalman import KalmanSettings
        from material_yolo import save_kalman

        try:
            settings = KalmanSettings(self.filter_enabled.get(),
                                      float(self.q_text.get()), float(self.r_text.get()))
            if save:
                save_kalman(self.config_path, settings)
        except (ValueError, OSError, TypeError) as error:
            self.filter_enabled.set(self.config["kalman"].enabled)
            self.filter_note.configure(text="检查 Q、R 数值或配置文件", foreground="#a51919")
            self.set_status(f"滤波参数未更新 · {error}", True)
            return
        self.config["kalman"] = settings
        if self.worker is not None:
            self.worker.kalman = settings
        state = "已保存" if save else "已应用"
        summary = f"Q={settings.q:g}   R={settings.r:g}" if settings.enabled else "输出原始中心"
        self.filter_note.configure(text=f"{state}   {summary}", foreground="#176c68")

    def set_status(self, message, error=False):
        self.status.configure(text=message, foreground="#a51919" if error else "")
        if error:
            print(message, file=sys.stderr, flush=True)
        if self.yolo and self.last_result is None:
            self.draw_result()

    def refresh_cameras(self):
        previous = self.camera_choice.get()
        try:
            self.cameras = enumerate_cameras(self.backend)
        except (OSError, RuntimeError, cv2.error) as error:
            self.set_status(f"枚举摄像头失败 · {error}", True)
            return
        values = [f"{item.index} · {item.name}" for item in self.cameras]
        self.camera_choice["values"] = values
        self.camera_choice.set(previous if previous in values else (values[0] if values else ""))
        if not values:
            self.set_status("没有发现摄像头，可以连接设备后刷新，或打开视频。")
        elif self.yolo and self.worker is None:
            usb = [i for i, camera in enumerate(self.cameras) if camera.name == "USB Camera"]
            if len(usb) == 1:
                self.camera_choice.current(usb[0])
            self.set_status("选择夹爪摄像头并点击「打开摄像头」，或点击「打开视频」回放。")

    def open_camera(self):
        selected = self.camera_choice.current()
        if not 0 <= selected < len(self.cameras):
            self.set_status("请先选择一个摄像头。", True)
            return
        camera = self.cameras[selected]
        self.request_source(Source(camera.index, self.backend, f"{camera.name}（编号 {camera.index}）"))

    def open_video(self, filename=None):
        filename = filename or filedialog.askopenfilename(
            initialdir=str(Path(__file__).with_name("recognition_videos")),
            title="选择物料视频",
            filetypes=[("视频", "*.mp4 *.avi *.mov *.mkv"), ("全部文件", "*.*")],
        )
        if not filename:
            return
        path = Path(filename).expanduser().resolve()
        if not path.is_file():
            self.set_status("找不到所选视频文件。", True)
            return
        self.request_source(Source(str(path), cv2.CAP_ANY, path.name, True))

    def reload_config(self):
        try:
            replacement = self.load_config(self.config_path)
        except (OSError, ValueError, KeyError, TypeError) as error:
            self.set_status(f"参数读取失败 · {error}", True)
            return
        self.config = replacement
        if self.yolo:
            self.sync_filter_fields()
            self.filter_note.configure(text="已重载配置", foreground="#176c68")
        source = self.pending_source or (self.worker.source if self.worker is not None else None)
        if source is not None:
            self.request_source(source)
        else:
            self.set_status("参数已重载。请选择摄像头或视频。")

    def request_source(self, source):
        # 切换来源时等待旧线程释放相机，防止两个线程同时占用同一设备。
        self.pending_source = source
        self.last_result = None
        self.draw_result()
        if self.worker is not None and self.worker.is_alive():
            self.worker.stop_event.set()
            self.set_status("正在切换画面来源……")
        else:
            self.start_pending()

    def start_pending(self):
        if self.pending_source is None or self.closing:
            return
        source, self.pending_source = self.pending_source, None
        self.frame_times.clear()
        self.worker = RecognitionWorker(source, self.config, self.detector_type)
        self.worker.start()
        prefix = "正在加载模型并打开" if self.yolo else "正在打开"
        self.set_status(f"{prefix} · {source.title}")
        self.draw_result()

    def poll_results(self):
        if self.closing:
            # 采集后端异常阻塞时也允许窗口退出，线程随进程结束，设备句柄由系统回收。
            if self.worker is None or not self.worker.is_alive() or monotonic() - self.close_started > 2:
                self.root.destroy()
                return
        elif self.pending_source is not None:
            if self.worker is None or not self.worker.is_alive():
                self.start_pending()
        elif self.worker is not None:
            try:
                result = self.worker.results.get_nowait()
            except Empty:
                pass
            else:
                self.last_result = result
                self.draw_result()
                if result.message:
                    self.set_status(result.message, result.failed)
                elif result.frame is not None:
                    height, width = result.frame.shape[:2]
                    self.frame_times.append(monotonic())
                    suffix = ""
                    if len(self.frame_times) > 1:
                        fps = (len(self.frame_times)-1) / (self.frame_times[-1]-self.frame_times[0])
                        suffix = f" · 显示 {fps:.1f} FPS"
                    self.set_status(f"{self.worker.source.title} · {width} × {height} · 检测 {result.elapsed_ms:.0f} ms{suffix}")
        self.root.after(10 if self.yolo else 25, self.poll_results)

    def draw_result(self):
        self.canvas.delete("all")
        self.table.delete(*self.table.get_children())
        result = self.last_result
        if result is None or result.frame is None:
            self.count_label.configure(text="0 个目标")
            if self.yolo:
                message = result.message if result and result.failed else self.status.cget("text")
                self.canvas.create_text(self.canvas.winfo_width()/2, self.canvas.winfo_height()/2,
                                        text=message, width=max(260, self.canvas.winfo_width()-60),
                                        fill="#f0f6fa", font=("Microsoft YaHei UI", 12), justify="center")
            return
        frame = result.frame
        height, width = frame.shape[:2]
        area_w, area_h = self.canvas.winfo_width(), self.canvas.winfo_height()
        scale = min(area_w / width, area_h / height)
        display_w, display_h = max(1, round(width * scale)), max(1, round(height * scale))
        offset_x, offset_y = (area_w - display_w) / 2, (area_h - display_h) / 2
        shown = frame.copy()
        detections = sorted(result.detections, key=lambda item: (item.color, item.track_id or 0, *item.center))
        color_counts = Counter()
        labels = []
        for item in detections:
            color_counts[item.color] += 1
            label = f"{item.name}{item.track_id or color_counts[item.color]}"
            labels.append((item, label))
            center = tuple(round(v) for v in item.center)
            axes = tuple(max(1, round(v / 2)) for v in item.axes)
            if self.yolo:
                raw = item.raw_center or item.center
                cv2.ellipse(shown, (raw, item.axes, item.angle), (20, 23, 27), 4, cv2.LINE_AA)
                cv2.ellipse(shown, (raw, item.axes, item.angle), item.draw_bgr, 2, cv2.LINE_AA)
                if item.track_id is not None:
                    cv2.circle(shown, tuple(round(v) for v in raw), 5, (0, 145, 255), 2, cv2.LINE_AA)
            else:
                cv2.ellipse(shown, center, axes, item.angle, 0, 360, item.draw_bgr, 2, cv2.LINE_AA)
            cv2.drawMarker(shown, center, (255, 255, 255), cv2.MARKER_CROSS, 13, 3, cv2.LINE_AA)
            cv2.drawMarker(shown, center, item.draw_bgr, cv2.MARKER_CROSS, 13, 1, cv2.LINE_AA)
            row = [label, f"{item.center[0]:.1f}", f"{item.center[1]:.1f}"]
            if self.yolo:
                row.extend([f"{item.score:.1%}", f"{raw[0]:.1f}, {raw[1]:.1f}"])
            self.table.insert("", "end", values=row)
        # 仅显示画面按窗口大小缩放。表格中的坐标和检测尺寸一直保留原图像素。
        resized = cv2.resize(shown, (display_w, display_h), interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_LINEAR)
        self.photo = ImageTk.PhotoImage(Image.fromarray(cv2.cvtColor(resized, cv2.COLOR_BGR2RGB)))
        self.canvas.create_image(offset_x, offset_y, anchor="nw", image=self.photo)
        for item, label in labels:
            x = offset_x + item.center[0] * scale
            y = offset_y + (item.center[1] - max(item.axes) / 2) * scale - 8
            x = min(max(x, 30), max(30, area_w - 30))
            y = min(max(y, 12), max(12, area_h - 12))
            # 中文标签由 Tk 渲染，避免 OpenCV 内置字体无法显示汉字。
            tag = self.canvas.create_text(x, y, text=label, fill="white", font=("Microsoft YaHei UI", 11, "bold"))
            box = self.canvas.bbox(tag)
            background = self.canvas.create_rectangle(box[0]-4, box[1]-2, box[2]+4, box[3]+2, fill="#20262c", outline="")
            self.canvas.tag_lower(background, tag)
        self.count_label.configure(text=f"{len(detections)} 个目标" if detections else "未找到可靠顶面")

        # 这是像素正方向提示。坐标原点仍在原始图像左上角，u 向右、v 向下。
        axis_x, axis_y = offset_x + 12, offset_y + display_h - 84
        self.canvas.create_rectangle(axis_x, axis_y, axis_x + 110, axis_y + 72,
                                     fill="#20262c", outline="", tags="pixel_axis")
        self.canvas.create_text(axis_x + 8, axis_y + 5, text="像素方向", anchor="nw",
                                fill="white", font=("Microsoft YaHei UI", 9), tags="pixel_axis")
        origin_x, origin_y = axis_x + 17, axis_y + 30
        self.canvas.create_line(origin_x, origin_y, axis_x + 77, origin_y,
                                arrow=tk.LAST, width=2, fill="#ffcc66", tags="pixel_u_arrow")
        self.canvas.create_text(axis_x + 91, origin_y, text="+u", fill="#ffcc66", tags="pixel_axis")
        self.canvas.create_line(origin_x, origin_y, origin_x, axis_y + 62,
                                arrow=tk.LAST, width=2, fill="#74d9ff", tags="pixel_v_arrow")
        self.canvas.create_text(origin_x + 17, axis_y + 59, text="+v", fill="#74d9ff", tags="pixel_axis")

    def close(self):
        if self.closing:
            return
        self.closing = True
        self.close_started = monotonic()
        self.pending_source = None
        if self.worker is not None:
            self.worker.stop_event.set()
        self.set_status("正在关闭相机……")


def main():
    parser = argparse.ArgumentParser(description="实时识别多种颜色物料的顶面圆心")
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--index", type=int, help="摄像头编号，先用 --list 查询")
    source.add_argument("--video", type=Path, help="用本地视频检查识别效果")
    source.add_argument("--list", action="store_true", help="只列出摄像头")
    parser.add_argument("--yolo", action="store_true", help="使用本地 YOLO11n-seg 模型")
    parser.add_argument("--config", type=Path, help="识别参数配置文件")
    args = parser.parse_args()
    try:
        if args.list:
            backend = cv2.CAP_DSHOW if sys.platform == "win32" else cv2.CAP_V4L2
            for camera in enumerate_cameras(backend):
                print(f"{camera.index}: {camera.name}")
            return 0
        root = tk.Tk()
        config = args.config or (Path(__file__).with_name("material_yolo.json") if args.yolo else DEFAULT_CONFIG)
        MaterialViewer(root, config, args.index, args.video, yolo=args.yolo)
        root.mainloop()
    except (OSError, ValueError, RuntimeError, KeyError, TypeError, tk.TclError, cv2.error) as error:
        print(f"识别窗口启动失败 · {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
