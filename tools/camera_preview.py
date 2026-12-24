"""用 OpenCV 打开摄像头，供安装和调试时查看实时画面。"""

import argparse
import sys

import cv2
from cv2_enumerate_cameras import enumerate_cameras


DEFAULT_CAMERA_NAME = "USB Camera"


def read_frame(capture):
    """读一帧；设备被拔掉或一直没有出图时给出明确提示。"""
    ok, frame = capture.read()
    if not ok or frame is None or frame.size == 0:
        raise RuntimeError("摄像头未返回画面。请检查连接，或关闭正在使用摄像头的软件。")
    return frame


def main():
    parser = argparse.ArgumentParser(description="查看 USB 摄像头的实时画面。")
    choice = parser.add_mutually_exclusive_group()
    choice.add_argument("--list", action="store_true", help="列出摄像头的编号和名称，不打开画面")
    choice.add_argument("--index", type=int, help="使用 --list 显示的编号")
    parser.add_argument("--check", action="store_true", help="只读取一帧并打印分辨率，不开窗口")
    args = parser.parse_args()

    # 枚举设备和打开设备必须使用同一套接口，否则同一个编号可能指向另一台摄像头。
    backend = cv2.CAP_DSHOW if sys.platform == "win32" else cv2.CAP_V4L2
    try:
        cameras = enumerate_cameras(backend)
        if args.list:
            for camera in cameras:
                print(f"{camera.index}: {camera.name}")
            if not cameras:
                print("没有找到摄像头。")
            return 0

        if args.index is None:
            matches = [camera for camera in cameras if camera.name == DEFAULT_CAMERA_NAME]
            if len(matches) != 1:
                raise RuntimeError(
                    f"无法唯一确定 {DEFAULT_CAMERA_NAME}。请先用 --list 查看，"
                    "再用 --index 指定编号。"
                )
            camera = matches[0]
        else:
            camera = next((item for item in cameras if item.index == args.index), None)
            if camera is None:
                raise RuntimeError("没有找到这个编号，请用 --list 查看当前可用设备。")

        capture = cv2.VideoCapture(camera.index, backend)
        try:
            if not capture.isOpened():
                raise RuntimeError(f"无法打开摄像头：{camera.name}。请检查连接或占用情况。")
            first_frame = read_frame(capture)
            height, width = first_frame.shape[:2]
            print(f"已读取 {camera.name}（编号 {camera.index}）：{width} × {height}", flush=True)
            if not args.check:
                try:
                    from camera_preview_window import run_preview
                except ImportError as error:
                    raise RuntimeError(f"缺少图形窗口依赖：{error}") from error
                run_preview(capture, first_frame, read_frame)
        finally:
            # 退出后释放设备，让下一次运行或其他程序可以继续使用。
            capture.release()
    except (RuntimeError, OSError, cv2.error) as error:
        print(f"摄像头预览失败：{error}", file=sys.stderr)
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
