# 物料顶面圆心实时识别

双击本目录的 start_material_detection.cmd 打开识别窗口。有且只有一台设备叫 USB Camera 时，程序自动打开它。否则在左上角选择摄像头，再点“打开摄像头”。

## 窗口怎么用

画面里用彩色圆圈标出检测到的顶部边缘，十字标出圆心，中文标签对应右上方表格中的目标。右上表格逐行列出所有目标的 u、v 坐标。u 从原图左边向右增加，v 从原图上边向下增加，单位为像素。

窗口缩放只改变显示大小，表格一直使用原始帧的坐标。红色1、红色2等编号按当前帧从左至右排列，并非持续跟踪 ID。检测到多个独立同色物料时也会有多行。同色物料贴在一起而掩膜连通时，本版可能只给出一个中心，需要分开摆放后验证。

可点击“打开视频”选取已有 MP4 或 AVI，按视频帧率回放并实时检测。播放结束后停留在最后一帧并显示结束提示。修改配置后点“重载参数”，摄像头会重新打开，视频会从头播放。按 Q、Esc 或关窗口退出。

命令行也可启动，以下在 PowerShell 运行：

```powershell
cd D:\super-moving-algorithm
.\.venv\Scripts\python.exe .\tools\material_viewer.py
```

查看设备：

```powershell
.\.venv\Scripts\python.exe .\tools\material_viewer.py --list
```

指定摄像头的示例，编号以当前查询结果为准：

```powershell
.\.venv\Scripts\python.exe .\tools\material_viewer.py --index 2
```

回放本次提供的测试视频：

```powershell
.\.venv\Scripts\python.exe .\tools\material_viewer.py --video .\tools\recognition_videos\video_20261213_144428_494413.mp4
```

## 算法如何计算中心

1. 整帧转换一次 HSV，为红、深蓝、绿、黄、浅青蓝分别建立掩膜。
2. 轻微开闭运算清除小噪声，找到颜色连通区域。
3. 在每个区域对应的原始灰度图上平滑并做霍夫圆检测。颜色掩膜只选区域，避免分割生成的硬边干扰圆检测。
4. 根据圆周边缘覆盖、圆内颜色占比、灰度一致性及尺寸合理性选择顶面。对于不符合本色且亮度高、饱和度低的反光像素，有限度地从颜色比例的分母中扣除，画出圆与圆心。内部 score 为形状筛选评分，不表示概率或毫米精度。
5. 遮挡、出画或运动模糊导致无可靠圆时，本帧不输出该目标的坐标。当前坐标未做时域平滑，后续接视觉伺服时再评估需要的滤波和延迟。

## 参数和适用范围

参数在 material_detection.json，程序旁边的文件会自动加载。以下默认值按提供的视频调整，视场、观察高度或曝光变动后需要重验。

| 参数 | 含义与调整方式 |
| --- | --- |
| colors[].ranges | 每种颜色自己的 HSV 下上限，每段为 [[Hmin,Smin,Vmin],[Hmax,Smax,Vmax]]。红色使用两段范围合并 |
| roi | [左,上,右,下]，相对画面宽高的 0–1 比例。当前 [0,0.2,1,1] 排除视频顶部的夹爪和灯具。目标出现在上方时调为 [0,0,1,1] |
| reference_size | 当前 [640,480]，半径和面积的参考分辨率。分辨率变化时程序按比例缩放参数，改变相机视场或拍照高度仍需重调 |
| radius_min / radius_max | 顶面半径范围，当前 24–43 像素。过宽容易把侧壁轮廓选成圆，过窄会漏掉大小变化的物料 |
| expected_radius | 当前 35 像素，用于给接近实测顶面尺寸的圆加分 |
| min_component_area | 最小颜色连通区域面积，当前 450 平方像素 |
| hough_edge_threshold | 霍夫边缘阈值，当前 60。降低可以找更弱的边缘，也可能增加候选 |
| hough_perfectness | 圆形边缘一致性阈值，当前 0.65。调高更严格，模糊时可能漏检 |
| min_color_fraction | 圆内部颜色像素比例下限，当前 0.65。降低会允许更多颜色缺失，但需同时复查误检 |
| highlight_saturation_max / highlight_value_min | 非本色像素同时满足 S < 90、V > 180 时作为高亮反光候选 |
| max_highlight_fraction | 最多忽略圆内 35% 的反光候选像素，其余仍参与颜色占比计算，避免大面积白色误认 |
| min_edge_support | 圆周附近有灰度边缘的比例下限，当前 0.45 |
| min_score | 综合评分下限，当前 0.70。提高会减少不可靠结果，也会增加漏检 |

本次小幅放宽了各色 S/V 下限，红色为 60/35、深蓝 95/35、绿色 85/25、黄色 75/60、浅青蓝 25/70。H 范围按各色分别设置。修改 Python 检测代码后需关闭并重新启动窗口，只有 JSON 参数变化时才可使用“重载参数”。

这版针对视频中的实心圆形顶面、相近观察高度和五种颜色。低灰度反差时可能漏检，浅青蓝在相近亮度的灰色背景上尤其需要检查。明显斜视、不同尺寸、贯通圆台环或重叠摆放需要额外样本验证。顶部拟合圆心是图像特征点，实际夹爪能否准确抓取还要用实物示教和对准试验核实。

文件分工为 material_detector.py 负责检测，material_detection.json 保存参数，material_viewer.py 负责相机、视频、界面与坐标表，start_material_detection.cmd 用项目虚拟环境启动。

沿用 tools/requirements-camera.txt 中的 OpenCV、cv2-enumerate-cameras、Pillow 和 Python 自带 Tkinter。首次在新电脑运行时，需要先准备项目虚拟环境及这些依赖。
