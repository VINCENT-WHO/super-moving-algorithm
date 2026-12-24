"""上位机搬运状态机。此模块无串口 I/O，只有确认到位才能推进动作。"""
from dataclasses import dataclass
from math import isfinite
from time import monotonic

from competition_task import parse_task
from competition_vision import servo_step, load_settings


@dataclass(frozen=True)
class Pose:
    yaw: float  # 板端实际角度，保留同一启动参考系
    x: float    # 电机反馈圈数
    z: float    # 电机反馈圈数

    def __post_init__(self):
        if not all(isfinite(v) for v in (self.yaw,self.x,self.z)):
            raise ValueError("姿态必须是有限数值")

    @classmethod
    def from_arm(cls,arm):
        if arm.busy or not (arm.zero and arm.x_ok and arm.z_ok):
            raise ValueError("等待各轴静止且反馈有效")
        return cls(arm.actual,arm.x/65536,arm.z/65536)

    @property
    def xy(self):
        return self.yaw,self.x


@dataclass(frozen=True)
class Action:
    operation: str
    value: object
    step: int


def target(job):
    if job.uses_ring:
        return "ring",job.ring
    return ("stack" if job.phase=="stack" else "material"),job.color


def itinerary(job,observed,poses):
    """根据实际观测姿态生成目标路径。空缺参数不会代入 0。"""
    slot = poses["slots"][job.slot-1]
    if not slot or poses["turn"] is None:
        raise ValueError("尚未示教车载槽位或转身过渡点")
    on_car = Pose(*slot)
    turn = tuple(poses["turn"])
    safe = poses["safe_z"]
    z = poses[{"load":"pick_z","retrieve":"retrieve_z","process":"process_z",
               "store":"store_z","stack":"stack_z"}[job.phase]]
    if safe is None or z is None or len(turn)!=2 or not all(map(isfinite,(*turn,safe,z))):
        raise ValueError("尚未示教安全高度、取放高度或过渡点")
    field = Pose(*observed.xy,z)
    start,end = (field,on_car) if job.to_car else (on_car,field)
    moves = [("grip","open"),("z",safe)]
    if not job.to_car:
        moves.append(("yaw_x",turn))
    moves.extend([("yaw_x",start.xy),("z",start.z),("grip","close"),
                  ("z",safe),("yaw_x",turn),("yaw_x",end.xy),("z",end.z),
                  ("grip","open"),("z",safe)])
    if job.to_car:
        moves.append(("yaw_x",turn))
    moves.extend([("yaw_x",observed.xy),("z",observed.z)])
    return moves


class Mission:
    """导航提交停车编号，视觉给出目标，执行器按序确认，放置后独立验收。"""
    def __init__(self,code,cfg=None):
        self.cfg = cfg or load_settings()
        self.jobs = parse_task(code)
        self.code = code
        self.index = self.serial = 0
        self.state = "park"
        self.park_id = self.memory = self.pending = None
        self.floors = {}
        self.moves = []
        self.after = float("-inf")

    @property
    def job(self):
        return self.jobs[self.index] if self.index < len(self.jobs) else None

    def abort(self):
        self.state = "halt"
        self.pending = self.memory = self.park_id = None
        self.moves.clear()

    def parked(self,station,park_id,now=None):
        if self.state != "park" or self.job.station != station or park_id is None:
            raise ValueError("当前任务与停车信息不匹配")
        if self.job.phase=="stack" and self.floors.get(self.job.color)!=self.job.ring:
            raise ValueError("尚未验收同色底座")
        self.park_id = park_id
        self.state = "align"
        self.after = monotonic() if now is None else now

    def require_park(self,park_id):
        if park_id is None or park_id!=self.park_id:
            self.abort()
            raise RuntimeError("停车参考失效，禁止复用原姿态")

    @property
    def vision_key(self):
        if self.state not in ("align","verify"):
            return None
        job = self.job
        if self.state=="verify":
            return "material",job.color
        return target(job)

    def observe(self,result,pose,park_id,limits=None,now=None):
        """静止后采集新帧。目标丢失、未标定或等待确认时不请求动作。"""
        self.require_park(park_id)
        if self.state!="align" or self.pending:
            return None
        now = monotonic() if now is None else now
        mode,goal = target(self.job)
        a = result.alignment
        if (not a or result.stamp<=self.after or not 0<=now-result.stamp<=self.cfg["max_gap_s"]
                or a.identity[0]!=goal or result.context!=(mode,goal,self.frame_token)):
            return None
        if not a.ready:
            if limits is None or max(map(abs,a.error))<=self.cfg["tolerance_px"]:
                return None
            change = servo_step(a,self.cfg["calibration"][mode],limits)
            if change is not None:
                return self._issue("relative_yaw_x",change)
            return None
        moves = itinerary(self.job,pose,self.cfg["poses"])
        self.memory = pose
        self.moves = moves
        self.state = "transfer"
        return self.next_action()

    @property
    def frame_token(self):
        # 每次动作后重建跟踪与稳定帧计数。
        return self.park_id,self.index,self.serial,self.state

    def _issue(self,operation,value):
        self.serial += 1
        self.pending = Action(operation,value,self.serial)
        return self.pending

    def next_action(self):
        if self.pending or self.state!="transfer":
            return None
        return self._issue(*self.moves[0])

    def confirm(self,action,park_id,success,now=None):
        self.require_park(park_id)
        if self.pending is None or self.pending!=action:
            raise ValueError("重复或过期的动作回执")
        if not success:
            self.abort()
            return
        self.pending = None
        self.after = monotonic() if now is None else now
        if self.state=="transfer":
            self.moves.pop(0)
            if not self.moves:
                self.state = "verify"

    def verify(self,park_id,success):
        """外部确认取料已入车、放料正确或确实叠了两层。颜色相同本身不能证明层数。"""
        self.require_park(park_id)
        if self.state!="verify":
            raise ValueError("尚未完成搬运")
        if not success:
            self.abort()
            return
        if self.job.phase=="store":
            self.floors[self.job.color] = self.job.ring
        self.index += 1
        self.state = "park" if self.job else "done"
        self.park_id = self.memory = None
