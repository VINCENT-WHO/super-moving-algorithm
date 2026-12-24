"""任务动作到 motion_link 的适配。没有自动打开串口或自动执行的入口。"""
from math import isfinite
from competition_flow import Pose
from competition_task import parse_task
from motion_link import make_plan, ProtocolError


def show_task(controller, code):
    code = code.strip().replace("＋","+")
    parse_task(code)
    return controller.exchange("display "+code,"display sent")


def _plan(axis, value):
    minimum = .2 if axis=="yaw" else .001
    if abs(value) < minimum:
        return None
    return make_plan(axis, 1 if value>0 else -1, f"{abs(value):.2f}" if axis=="yaw" else f"{abs(value):.6f}")


def convert(action, pose, bounds):
    """bounds 必须为实测反馈范围。Yaw 单位度，X/Z 单位反馈圈。"""
    op,v = action.operation,action.value
    if op=="grip":
        if v not in ("open","close"):
            raise ValueError("夹爪动作无效")
        return [make_plan("grip",1 if v=="open" else -1,0)]
    if op=="relative_yaw_x":
        # 标定输入 X 为指令圈，反馈方向与指令相反。
        goals = {"yaw":pose.yaw+v[0],"x":pose.x-v[1]}
    elif op=="yaw_x":
        goals = dict(yaw=v[0],x=v[1])
    elif op=="z":
        goals = dict(z=v)
    else:
        raise ValueError("未知动作")
    plans = []
    for axis,dest in goals.items():
        limits = bounds.get(axis)
        actual = getattr(pose,axis)
        if not limits or len(limits)!=2 or not all(map(isfinite,(*limits,dest,actual))):
            raise ValueError(f"{axis} 缺少有效行程范围")
        low,high = limits
        if not (low<=actual<=high and low<=dest<=high):
            raise ValueError(f"{axis} 超出实测范围")
        sign = 1 if axis=="yaw" else -1
        p = _plan(axis,(dest-actual)*sign)
        if p:
            if not low<=actual+sign*p.value<=high:
                raise ValueError("取整后会越过行程边界")
            plans.append(p)
    return plans


def execute_one(mission,action,controller,current_park,bounds):
    """只在外部明确调用时执行当前一项。current_park 应实时返回静止编号，移动时返回 None。"""
    if action is None or action!=mission.pending:
        raise ValueError("动作已失效")
    try:
        mission.require_park(current_park())
        pose = Pose.from_arm(controller.arm())
        plans = convert(action,pose,bounds)
        if action.operation=="relative_yaw_x" and not plans:
            raise ProtocolError("视觉修正小于控制分辨率，请检查增益和标定")
        for plan in plans:
            mission.require_park(current_park())
            controller.execute(plan)
        mission.confirm(action,current_park(),True)
    except Exception:
        mission.abort()
        controller.stop()
        raise
