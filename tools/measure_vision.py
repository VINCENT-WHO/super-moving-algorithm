"""交互式填写三组实测点。不会驱动电机。"""
from competition_vision import calibrate, CONFIG, load_settings
import json


def pair(label):
    return list(map(float,input(label+"  u v > ").replace(","," ").split()))


def main():
    cfg = load_settings()
    mode = {"1":"material","2":"ring","3":"stack"}[input("1 取料   2 放置圈   3 码垛底座 > ").strip()]
    print("同一高度、同一目标、正向画面。两次移动都从原位开始，方向须带符号。")
    start = pair("原位")
    dy = float(input("Yaw 实际指令角度（度） > "))
    yaw = pair("只转 Yaw 后")
    dx = float(input("回原位后 X 实际指令圈数 > "))
    x = pair("只动 X 后")
    j = calibrate(start,yaw,x,dy,dx)
    print("像素变化矩阵",j)
    if input("确认保存请输入 YES > ").strip()=="YES":
        cfg["calibration"][mode] = j
        tmp = CONFIG.with_suffix(".measure")
        tmp.write_text(json.dumps(cfg,indent=2)+"\n","utf8")
        tmp.replace(CONFIG)
        print("已保存。视觉窗口点重载参数。")


if __name__=="__main__":
    try:
        main()
    except (KeyError,ValueError,OSError) as exc:
        print("测量未保存",exc)
