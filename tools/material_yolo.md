# 六色物料顶面识别

双击 [start_material_yolo.cmd](start_material_yolo.cmd) 打开窗口。程序只读取摄像头或录像，不会发送机械臂或底盘指令。

- 如果只检测到一个名为 USB Camera 的设备，会自动打开它。其他情况请在下拉列表选择设备并点“打开摄像头”。设备编号取决于当前连接。先启动后插相机时点“刷新设备”，再打开。若提示占用，先关闭相机预览或其他使用相机的窗口。
- “打开视频”用于回放本地录像。首次加载模型需要几秒。按 Esc、Q 或关闭窗口退出。
- 彩色椭圆是当帧拟合的顶面，橙圈是原始中心，十字是输出中心。表格的 u、v 是输出坐标，最右一列是原始坐标。使用 competition.json，默认先旋转 180° 再按 ROI 识别，紫菱形表示预测点。单位为正向全图像素，原点在左上角，u 向右、v 向下。
- 状态栏显示实际画面分辨率、检测耗时和显示帧率。默认摄像头请求 640 × 480。中心坐标是未经手眼标定的图像测量值，置信度无法保证圆心误差。
- 模型位于 [models/material_top_v1_1/best.pt](../models/material_top_v1_1/best.pt)，来自正式训练 arm_top_01 的最佳权重。使用 CPU 离线推理，输入尺寸 640。按每个实例的原图掩膜找最大外轮廓，再调用 OpenCV fitEllipse 拟合。
- 在 [material_yolo.json](material_yolo.json) 中调整 confidence（默认 0.25）或 iou（非极大值抑制阈值，默认 0.7），保存后点“重载参数”，当前视频会重新开始。原有 [HSV 识别入口](start_material_detection.cmd) 仍可使用。

## 实测调参

1. 用同一高度和照明拍静止物料。默认开启常速度卡尔曼滤波，Q = 0.08，R = 1.0。取消勾选可直接输出原始圆心，重新勾选从当前观测初始化。
2. 可用箭头微调，也可输入数值并按回车或点“应用”。下一帧起生效，不会重开相机或从头播放。每次实际改变设置后会重新初始化滤波器。点“保存参数”写入当前 JSON，下次启动沿用。
3. 若静止中心仍抖，先固定 Q，将 R 从 1 调到 2 或 4。若运动跟随慢，先固定 R，把 Q 从 0.08 调到 0.16 或 0.32。每次只调一项，对比静止、匀速、起停和换向。不能仅用静止效果判断好坏。
4. Q 控制运动模型的过程噪声，R 是单轴中心测量噪声方差（px²），两者都必须为正。Q 使用 1/30 秒为时间单位的连续白噪声加速度模型。实际增益由滤波器逐帧计算，Q 和 R 无需相加等于 1。

跟踪器按颜色和预测位置一对一关联同色目标。短暂漏检时保留内部状态，未检出就不输出坐标。连续漏检超过 3 帧或距上次观测超过 0.18 秒后，重新出现时按新物料初始化。切换来源、分辨率变化、时间倒退和改变设置时重置。编号仅用于当前跟踪过程，交叉遮挡时仍可能换号。关闭滤波时编号按当前帧排序。

## 在仓库根目录使用 PowerShell

~~~powershell
.\tools\start_material_yolo.cmd --list
.\tools\start_material_yolo.cmd --index 2
.\tools\start_material_yolo.cmd --video "D:\super-moving-algorithm\tools\recognition_videos\green and red and blue.mp4"
~~~

示例中的编号 2 需替换为实际设备编号。启动器使用仓库 .venv，不依赖 D 盘训练目录。当前已验证的版本为 Python 3.14、PyTorch 2.12.1 CPU、torchvision 0.27.1、Ultralytics 8.4.87、OpenCV 5.0.0.93、Pillow 12.1.1、cv2-enumerate-cameras 1.4.0。

## 在其他算法里调用

直接调用底层识别器不会旋转或裁剪，比赛流程请使用 competition_vision.Vision。下面从 tools 目录导入底层识别器。只创建一次实例，循环调用 detect(frame)，其中 frame 是 OpenCV BGR 图像。

~~~python
from material_yolo import YoloMaterialDetector

detector = YoloMaterialDetector()
# 每次成功读取一帧后
for item in detector.detect(frame):
    u, v = item.center
    print(item.color, item.track_id, u, v, item.raw_center, item.score)
~~~

连续帧调用 detect(frame) 时 item.center 是滤波输出，item.raw_center 是当帧拟合值。录像可传入 detect(frame, timestamp=frame_index/fps)，时间戳单位为秒。切换来源时调用 detector.tracker.reset()。对独立样本使用 detector.detect_raw(frame)，直接读取 item.center，不跨图片滤波。未检出目标时返回空列表。item.axes 为椭圆两条轴的直径，角度单位为度。

