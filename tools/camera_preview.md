# 摄像头实时预览与采集

[camera_preview.py](./camera_preview.py) 用 OpenCV 读取摄像头。程序里的每帧是按蓝、绿、红通道排列的 BGR 图像。预览随窗口等比显示，保存使用相机读出的完整画面，不带按钮或其他界面元素。

## 启动窗口（Windows）

插上 USB 摄像头，双击 [start_camera_preview.cmd](./start_camera_preview.cmd) 打开拍照录像窗口。也可以在 PowerShell 里运行：

```powershell
Set-Location 'D:\super-moving-algorithm'
.\.venv\Scripts\python.exe .\tools\camera_preview.py
```

设备列表里只有一台名为 `USB Camera` 的摄像头时，脚本会自动打开它。

## 拍照和录像

| 操作 | 使用方法 | 保存结果 |
| --- | --- | --- |
| 拍照 | 点击窗口右上角的相机图标，或按 **P** | 一次保存一张原分辨率、无损 PNG，写入 `tools/calibration_photos/` |
| 录像 | 点击右上角的摄像机图标，或按 **R**。再次点击或按 **R** 结束 | 写入 `tools/recognition_videos/`，优先用 MP4（mp4v），编码器不可用时改用 AVI（MJPG）。视频只有画面 |

首次保存时自动创建对应目录。若相机宽度或高度是奇数，录像会在右边或底边补一个像素以兼容编码器，PNG 仍保留原尺寸。按 **Q**、**Esc** 或点窗口右上角的 **×** 退出。退出时会先结束正在进行的录像，再释放相机。

拍棋盘格时，保持相机的分辨率和焦距与日后运行识别时一致。取景要覆盖中央、四角及不同倾角，保持棋盘格完整、清晰，注意补光反光。拍识别素材时，用夹爪上的补光和实际背景，让六种颜色依次进入画面并移动到不同位置，记下出现顺序。

## 查编号和换摄像头

在仓库根目录运行：

```powershell
.\.venv\Scripts\python.exe .\tools\camera_preview.py --list
```

设备名称左边的数字就是编号。本次在这台电脑上查到外接摄像头显示为 `0: USB Camera`。插拔设备后编号可能变化，以刚查到的列表为准。以下用编号 `0` 作示例：

```powershell
.\.venv\Scripts\python.exe .\tools\camera_preview.py --index 0
```

加上 `--check` 时只读取一帧并打印分辨率：

```powershell
.\.venv\Scripts\python.exe .\tools\camera_preview.py --index 0 --check
```

如果能列出设备但读不到画面，先关闭可能正在占用摄像头的应用，再重试。

## 安装依赖

在已有的虚拟环境里更新依赖。换电脑时，先在仓库根目录运行 `python -m venv .venv` 创建虚拟环境。

```powershell
.\.venv\Scripts\python.exe -m pip install -r .\tools\requirements-camera.txt
```

预览窗口使用 Tkinter 和 Pillow。Windows 的 Python 安装通常已包含 Tkinter。Ubuntu 或 Armbian 如果提示缺少 `tkinter`，可在系统侧安装 `python3-tk`。
