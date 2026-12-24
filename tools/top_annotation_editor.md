# 物料顶面标注修正工具

双击 [start_annotation_editor.cmd](start_annotation_editor.cmd)。它使用仓库的 .venv，默认打开 [material_top_v1_1](../datasets/material_top_v1_1)。使用时请先结束正在读取同一份数据的训练任务，避免训练到一半时目录内容发生变化。

## 快速复核

1. 勾选“优先复核”查看仍有星号的图片，或者直接在编号框输入 v02_f00300 后回车。编号跳转到筛选范围外的图片时，会清除原筛选。
2. 观察顶面小端，按空格切换原图与标注。点选椭圆或右侧物料列表。星号代表优先复核，整张图片可能有多个星号目标。
3. 修正本图所有物料后按 Enter。它确认整张图、清除本图星号、保存所有暂存修改并进入下一张。参数输入框内的 Enter 只应用参数，编号框内的 Enter 只跳转。
4. 只想保存修改而不确认整帧时按 Ctrl+S。原来已确认的图片再编辑时回到待复核。关闭窗口时若有未保存修改会提示。
5. 重新打开 [review.html](../datasets/material_top_v1_1/review.html) 或按 Ctrl+F5 刷新可查看保存结果。浏览器页面用于查看，编辑请使用本工具。

## 操作

| 操作 | 作用 |
|---|---|
| 左键拖动十字或椭圆内部 | 平移中心 |
| 拖动青色方块 | 调整对应半轴 |
| 拖动黄色圆点 | 旋转椭圆 |
| 滚轮、Shift + 滚轮 | 等比缩放椭圆，长半轴每次改变 1 或 0.25 px |
| Ctrl + 滚轮、中键拖动、适配 | 缩放图像、平移视野、恢复全图 |
| 右键物料或点右侧颜色按钮 | 换颜色 |
| A | 进入添加模式，先选择颜色，再从顶面中心向外拖出半径 |
| Delete | 删除选中物料。删掉最后一件会保留空标签，训练时作负样本 |
| D | 标记整帧废弃。保存后在“已废弃”筛选里按 D 并保存可恢复 |
| ←、→ | 切换图片，修改暂存在本次窗口中 |
| Ctrl+Z | 撤销本次窗口内的上一步。撤销已写入的操作后要再次保存 |
| Esc | 放弃当前输入、拖动或添加模式 |

椭圆采用原图像素坐标，右下为正方向，角度从水平向右顺时针计量。编辑数值后点“应用参数”。半轴最小 2 像素，整个椭圆必须在画面内。勾选“优先复核”会和其他筛选条件同时生效。想查看已确认的历史星号样本时，取消勾选并在状态中选择“原优先帧”。“已修改”可同时属于“待复核”或“已复核”。

## 保存与备份

- 同步更新有效帧的 annotations.json、centers.csv、selection.csv、review.html、相关 YOLO TXT 标签及 review_progress.json。每个顶面 96 个轮廓点。人工改动几何参数后自动拟合评分留空。同色物料按帧内实例顺序逐行对应。
- 首次写入前自动生成 .editor/original.zip，保存原标注、标签、配置和审阅页。原始图片不重编码。废弃图片及其标签移到 .editor/excluded 下，恢复时原样移回。不要删除 .editor 目录或 review_progress.json。
- 修改训练内容后清除对应划分的 .cache，validation.json 标为 RECHECK_REQUIRED。重新运行 check_dataset.py 可更新验收报告。audit 下的报告保留为 v1.1 发布时的历史记录。
- 每次保存先暂存到 .editor/transaction。异常中断后重新启动会恢复未完成的写入。同一数据集只能同时打开一个编辑窗口。若提示文件被占用，请先关闭正在编辑 CSV 的表格软件。

## 命令行

在项目根目录执行。第一行启动编辑器，第二行进行保存后的数据验收，第三行在临时样本上运行工具自测。

~~~powershell
.\.venv\Scripts\python.exe -B -X utf8 tools\top_annotation_editor.py
.\.venv\Scripts\python.exe -B -X utf8 datasets\material_top_v1_1\check_dataset.py
.\.venv\Scripts\python.exe -B -X utf8 tools\test_top_annotation_editor.py
~~~

