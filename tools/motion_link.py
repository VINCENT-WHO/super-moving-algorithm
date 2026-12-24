"""RoboMaster A 板 UART7 文本协议。界面与串口在不同线程运行，动作不重发。"""
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import re
from threading import Event
from time import monotonic

import serial

PULSES = 3200
COUNTS = 65536
# 旧固件只允许这些单次脉冲数。绝不将大动作拆成一串旧指令。
LIMIT = {"x": 320, "z": 800}
AXIS_RPM = {"x": 30, "z": 90}
OLD_FIRMWARE = "A 板未支持连续运动，请更新固件。本次未下发动作。"
CHASSIS = ("forward", "side", "turn")
ARM = ("x", "z", "yaw", "absolute", "grip")
FLOAT = r"-?[0-9]+(?:\.[0-9]+)?"


class ProtocolError(RuntimeError):
    pass


class Cancelled(ProtocolError):
    pass


def number(text, low, high):
    text = str(text).strip()
    if not re.fullmatch(r"(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)", text) or len(text) > 16:
        raise ValueError("请输入非负数字，方向用按钮选择")
    try:
        value = Decimal(text)
    except InvalidOperation:
        raise ValueError("数值格式不正确") from None
    if not Decimal(str(low)) <= value <= Decimal(str(high)):
        raise ValueError(f"允许范围 {low} 至 {high}")
    return value


def fmt(x):
    return f"{x:.7f}".rstrip("0").rstrip(".") if x else "0"


@dataclass(frozen=True)
class Plan:
    kind: str
    value: float
    command: str
    speed: int = 0

    @property
    def continuous(self):
        return self.command.startswith(("arm run ", "arm rotate "))

    @property
    def travel_time(self):
        if self.kind in AXIS_RPM:
            return abs(self.value) * 60 / AXIS_RPM[self.kind]
        if self.kind == "yaw":
            return abs(self.value) / 8.0
        return 0.0


def make_plan(kind, direction, amount, rpm=30):
    if direction not in (-1, 1):
        raise ValueError("请选择方向")
    if kind in LIMIT:
        turns = number(amount, "0.001", 10)
        pulses = int((turns * PULSES).to_integral_value(rounding=ROUND_HALF_UP))
        prefix = "arm run" if pulses > LIMIT[kind] else "arm"
        return Plan(kind, direction * pulses/PULSES, f"{prefix} {kind} {direction * pulses}")
    if kind == "grip":
        return Plan(kind, direction, "arm grip " + ("open" if direction > 0 else "close"))
    if kind in ("yaw", "absolute"):
        degrees = number(amount, 0 if kind == "absolute" else ".2", 30 if kind == "absolute" else 180)
        if degrees != degrees.quantize(Decimal(".01")):
            raise ValueError("角度最多保留两位小数")
        val = direction * float(degrees)
        verb = "yaw" if kind == "absolute" else ("rotate" if degrees > 3 else "dyaw")
        return Plan(kind, val, f"arm {verb} {fmt(val)}")
    if kind not in CHASSIS:
        raise ValueError("未知模式")
    value = number(amount, 2 if kind == "turn" else 0.5, 90 if kind == "turn" else 200)
    if value != value.quantize(Decimal(".01")):
        raise ValueError("数值最多保留两位小数")
    speed = number(rpm, 10, 120)
    if speed != int(speed):
        raise ValueError("底盘速度请输入整数")
    val = direction * float(value)
    cmd = {"forward": f"move {fmt(val)} 0", "side": f"move 0 {fmt(val)}", "turn": f"turn {fmt(val)}"}
    return Plan(kind, val, cmd[kind], int(speed))


@dataclass(frozen=True)
class Arm:
    zero: int
    active: int
    actual: float
    target: float
    settled: int
    x: int
    x_ok: int
    z: int
    z_ok: int
    grip: str
    jog: str

    @property
    def busy(self):
        return self.jog.endswith(":moving") or bool(self.active and not self.settled)


@dataclass(frozen=True)
class Base:
    state: int
    x: float
    y: float
    yaw: float
    speed: float
    tx: float = 0.
    ty: float = 0.


def parse_arm(line):
    m = re.fullmatch(rf"yaw zero=([01]) active=([01]) actual=({FLOAT}) target=({FLOAT})"
                     r" deg settled=([01]) x=(-?\d+) x_ok=([01]) z=(-?\d+) z_ok=([01]) "
                     r"grip_cmd=(open|close) jog=([-xz]:[a-z_]+)", line)
    if not m:
        raise ProtocolError("机械臂状态格式异常，请确认固件支持 arm dyaw 和 settled")
    fields = m.groups()
    return Arm(*(fn(v) for fn,v in zip((int,int,float,float,int,int,int,int,int,str,str),fields)))


def parse_base(line):
    turn = re.fullmatch(rf"turn target_yaw={FLOAT} actual_yaw=({FLOAT}) error={FLOAT} deg", line)
    if turn:
        return Base(1, 0, 0, float(turn[1]), 0)
    m = re.match(rf"state=([0-4]) target=\(({FLOAT}),\s*({FLOAT})\)cm measured=\(({FLOAT}),\s*({FLOAT})\)cm "
                 rf"speed=({FLOAT})rpm yaw=\({FLOAT} -> ({FLOAT})\)deg", line)
    if not m:
        raise ProtocolError("底盘状态格式异常")
    return Base(int(m[1]),float(m[4]),float(m[5]),float(m[7]),float(m[6]),float(m[2]),float(m[3]))


def connect(port):
    link = serial.Serial(port=None, baudrate=115200, timeout=.025, write_timeout=.15)
    link.port = port
    link.dtr = link.rts = False
    link.open()
    return link


class Controller:
    def __init__(self, link, notify, cancel=None):
        self.link = link
        self.notify = notify
        self.cancel = cancel or Event()
        self.pending = bytearray()
        self.continuous = None
        self.has_diag = False
        self.in_motion = False
        self.turn_done = False

    def check(self):
        if self.cancel.is_set():
            raise Cancelled("已取消后续动作")

    def exchange(self, cmd, expected, stopping=False):
        if not stopping:
            self.check()
        if cmd not in ("status", "arm status", "arm watch"):
            self.notify("log", "→ " + cmd)
        data = (cmd + "\r\n").encode("ascii")
        if self.link.write(data) != len(data):
            raise ProtocolError("串口写入不完整")
        deadline = monotonic() + .85
        while monotonic() < deadline:
            if not stopping:
                self.check()
            if b"\n" not in self.pending:
                self.pending.extend(self.link.read(min(1024, self.link.in_waiting or 1)))
                if len(self.pending) > 4096:
                    raise ProtocolError("串口回包过长")
                continue
            line, _, self.pending = self.pending.partition(b"\n")
            text = line.decode("ascii", "replace").strip()
            if not text:
                continue
            if text.startswith("ERR:") and not stopping:
                raise ProtocolError(text)
            if text == "turn done":
                self.turn_done = True
            if text.startswith(expected):
                return text
            self.notify("log", "← " + text[:150])
        raise ProtocolError(f"{cmd} 未收到有效回包")

    def stop(self):
        self.pending.clear()
        reply = self.exchange("stop", "stop accepted", stopping=True)
        self.notify("log", "← " + reply)
        self.in_motion = False
        return "A 板已接收停止请求，夹爪保持原指令"

    def arm(self, watch=False):
        arm = parse_arm(self.exchange("arm watch" if watch else "arm status", "yaw zero="))
        self.notify("arm", arm)
        return arm

    def base(self):
        base = parse_base(self.exchange("status", ("state=", "turn target_yaw=")))
        self.notify("base", base)
        return base

    def snapshot(self):
        arm, base = self.arm(), self.base()
        if self.continuous is None:
            # 旧板也有 help，查询能力不会使电机转动。
            menu = self.exchange("help", "move ")
            self.continuous = "arm run " in menu and "arm rotate " in menu and "arm watch" in menu
            self.has_diag = " | diag | " in menu
            self.notify("version", self.continuous)
        if self.has_diag and not self.in_motion:
            self.notify("log", self.exchange("diag","diag "))
        return arm, base

    def wait(self, seconds):
        if self.cancel.wait(seconds):
            raise Cancelled("操作员请求停止")

    def execute(self, plan):
        arm, base = self.snapshot()
        if plan.continuous and not self.continuous:
            raise ProtocolError(OLD_FIRMWARE)
        if arm.busy or base.state in (1, 2):
            raise ProtocolError("已有动作未结束，不追加指令")
        if arm.jog not in ("-:reached", "-:idle", "-:stopped"):
            raise ProtocolError(f"上次点动异常 {arm.jog}，检查机构后先停止并复查")
        if plan.kind in ARM and (not arm.zero or base.state == 4):
            raise ProtocolError("Yaw 或底盘反馈异常，请检查供电与 CAN")
        if plan.kind in LIMIT and not getattr(arm,plan.kind+"_ok"):
            raise ProtocolError("所选轴位置反馈无效")
        if plan.kind == "absolute" and abs(arm.actual)>32:
            raise ProtocolError("当前角度超出绝对定位调试区，请改用相对转动")
        if plan.kind in CHASSIS:
            if base.state == 4:
                raise ProtocolError("底盘反馈丢失，检查后先停止并复查")
            reply = self.exchange(f"speed {plan.speed}", "speed set to ")
            if not re.fullmatch(rf"speed set to {FLOAT} rpm",reply) or abs(float(reply.split()[-2])-plan.speed)>.01:
                raise ProtocolError("底盘速度上限回读不符")
            self.in_motion = True
            return self.drive(plan, base)
        if plan.kind == "grip":
            self.in_motion = True
            self.exchange(plan.command, plan.command+" commanded")
            self.wait(.35)
            if self.arm().grip != plan.command.split()[-1]:
                raise ProtocolError("夹爪指令回读不符")
            self.in_motion = False
            return "已回读夹爪指令，无夹持传感器"
        self.check()
        self.in_motion = True
        self.notify("progress", (0., "等待位置反馈"))
        if plan.kind in LIMIT:
            result = self.jog(plan, arm)
        else:
            result = self.yaw(plan, arm)
        self.in_motion = False
        return result

    def jog(self, plan, before):
        axis = plan.kind
        origin = getattr(before, axis)
        expected = -plan.value * COUNTS
        self.notify("log", f"{axis.upper()} 起点 {origin}，目标变化 {expected:+.0f} 计数")
        self.exchange(plan.command, "arm run accepted" if plan.continuous else "arm jog accepted")
        deadline = monotonic() + 2.0 + 1.5 * plan.travel_time
        while monotonic() < deadline:
            self.wait(.08)
            a = self.arm(watch=plan.continuous)
            if not a.zero or not getattr(a, axis + "_ok"):
                raise ProtocolError("电机反馈失效")
            # 匹配 STM32 有符号 32 位位置计数的回绕。
            delta = (getattr(a, axis) - origin + 2**31) % 2**32 - 2**31
            turns = -delta / COUNTS
            self.notify("distance", turns)
            self.notify("progress", (turns/plan.value, f"实际 {turns:+.4f} / 目标 {plan.value:+.4f} 圈"))
            if a.jog == "-:reached":
                self.notify("log", f"{axis.upper()} 终点 {getattr(a, axis)}，位移 {delta:+d} 计数")
                if delta * expected <= 0 or abs(delta-expected) > 110:
                    raise ProtocolError(f"位置变化与指令不符，实际 {delta}，预期 {expected:.0f}")
                return turns
            if a.jog != axis + ":moving":
                raise ProtocolError(f"运动未到位，固件报告 {a.jog}，已走 {turns:+.5f} 圈")
            if (delta * expected < 0 and abs(delta)>80) or abs(delta)>abs(expected)+160:
                raise ProtocolError("轴反馈反向或越程")
        raise ProtocolError("本次运动超时")

    def yaw(self, plan, before):
        verb = plan.command.split()[1]
        self.exchange(plan.command, f"arm {verb} accepted")
        expected = plan.value + (before.actual if plan.kind == "yaw" else 0)
        change = expected - before.actual
        end = monotonic() + (3.5 + 1.5*plan.travel_time if plan.kind == "yaw" else 11)
        while monotonic() < end:
            self.wait(.1)
            a = self.arm(watch=plan.continuous)
            if not a.zero or not a.active or abs(a.target-expected)>.35:
                raise ProtocolError("Yaw 反馈丢失、目标不符或控制器已退出")
            self.notify("progress", ((a.actual-before.actual)/change if change else 0,
                                     f"实际 {a.actual:.2f}° / 目标 {a.target:.2f}°"))
            if a.settled and abs(a.actual-expected)<.5:
                return f"Yaw 到位  {a.actual:.2f}°  ·  变化 {a.actual-before.actual:+.2f}°"
        raise ProtocolError("Yaw 未按时到位")

    def drive(self, plan, start):
        turn=plan.kind=="turn"
        self.turn_done=False
        self.notify("progress", (0., "等待底盘反馈"))
        self.exchange(plan.command, "turn accepted" if turn else "move accepted:")
        end=monotonic()+(17 if turn else 6+abs(plan.value)/(plan.speed*.2))
        active=False
        progress_time=monotonic()
        peak=0.
        while monotonic()<end:
            self.wait(.16)
            b=self.base()
            if self.has_diag and (not active or b.state in (0,3,4)):
                self.notify("log",self.exchange("diag","diag "))
            moved = start.yaw-b.yaw if turn else b.x if plan.kind=="forward" else b.y
            unit = "°" if turn else "cm"
            self.notify("progress", (moved/plan.value, f"实测 {moved:+.2f} / 目标 {plan.value:+.2f} {unit}"))
            if b.state in (0,4):
                raise ProtocolError("底盘提前退出或轮速反馈丢失")
            if b.state==3:
                if turn:
                    if not (active or self.turn_done):
                        raise ProtocolError("未能确认本次转向执行")
                    return f"转向到位  ·  IMU 变化 {b.yaw-start.yaw:+.2f}°"
                expected=(plan.value,0) if plan.kind=="forward" else (0,plan.value)
                if abs(b.tx-expected[0])>.02 or abs(b.ty-expected[1])>.02:
                    raise ProtocolError("底盘回报的目标与请求不符")
                return f"底盘到位  ·  X {b.x:.2f} cm   Y {b.y:.2f} cm"
            active=True
            if not turn:
                moved=(b.x if plan.kind=="forward" else b.y)*(1 if plan.value>0 else -1)
                if moved > peak+.1:
                    peak,progress_time=moved,monotonic()
                if moved < -1 or moved>abs(plan.value)+3 or monotonic()-progress_time>3:
                    raise ProtocolError("底盘反馈反向、越程或无进展")
        raise ProtocolError("底盘未按时到位")

