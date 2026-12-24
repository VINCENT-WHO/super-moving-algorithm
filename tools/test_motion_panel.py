"""仅模拟 UART7。运行测试不会打开串口。"""
import csv
from pathlib import Path
from queue import Queue
from tempfile import TemporaryDirectory
import time
import unittest

from motion_link import Controller, ProtocolError, make_plan, parse_arm, parse_base
from motion_panel import Worker, save_record

ARM = ("yaw zero=1 active={active} actual={yaw:.2f} target={yaw:.2f} deg settled={active} "
       "x={x} x_ok=1 z={z} z_ok=1 grip_cmd={grip} jog={jog}")
BASE = ("state={state} target=({x}, {y})cm measured=({x}, {y})cm "
        "speed={speed:.2f}rpm yaw=(0.00 -> {yaw:.2f})deg error=0.00deg drift=0.00deg/s profile=(0.00/0.00cm, 0.00cm/s)")


class Sim:
    def __init__(self):
        self.arm=dict(x=-4739,z=-11513,yaw=173.78,active=0,grip="open",jog="-:idle")
        self.base=dict(x=0,y=0,state=0,speed=120,yaw=0)
        self.continuous=False
        self.sent=[]
        self.rx=bytearray()
        self.fault=None
        self.issued=False

    def __enter__(self):return self
    def __exit__(self,*args):pass

    @property
    def in_waiting(self):return len(self.rx)

    def read(self,n):
        n=min(n,9)
        data=self.rx[:n]
        del self.rx[:n]
        return bytes(data)

    def write(self,data):
        assert data.endswith(b"\r\n")
        cmd=data.decode().strip()
        self.sent.append(cmd)
        name=cmd.split()
        if cmd=="status":line=BASE.format(**self.base)
        elif cmd=="help":
            line="move <x_cm> <y_cm> | arm status | arm x <pulses> | arm z <pulses>"
            if self.continuous:
                line+=" | arm run x|z <pulses> | arm rotate <deg> | arm watch"
        elif cmd in ("arm status","arm watch"):line=ARM.format(**self.arm)
        elif cmd=="stop":
            line="stop accepted"
            self.arm["jog"]="-:stopped"
            self.base["state"]=0
        elif cmd.startswith(("arm x ","arm z ","arm run ")):
            if name[1]=="run":
                assert self.continuous
                name.pop(1)
            self.issued=True
            mult=1 if self.fault=="reverse" else -1
            self.arm[name[1]]+=mult*round(int(name[2])*65536/3200)
            self.arm["jog"]={"hold":name[1]+":moving","abort":"-:aborted"}.get(self.fault,"-:reached")
            line="arm run accepted" if cmd.startswith("arm run ") else "arm jog accepted"
        elif cmd.startswith("arm grip "):
            self.arm["grip"]=name[2]
            line=cmd+" commanded"
        elif cmd.startswith(("arm dyaw ","arm yaw ","arm rotate ")):
            self.arm["active"]=1
            self.arm["yaw"]=(self.arm["yaw"] if name[1] in ("dyaw","rotate") else 0)+float(name[2])
            line="arm "+name[1]+" accepted"
        elif cmd.startswith("speed "):
            self.base["speed"]=int(name[1])
            line="speed set to "+name[1]+".00 rpm"
        elif cmd.startswith("turn "):
            self.base.update(state=3,yaw=-float(name[1]))
            line="turn accepted\r\nturn done"
        elif cmd.startswith("move "):
            self.base.update(state=3,x=float(name[1]),y=float(name[2]))
            line="move accepted: x=5.00 y=0.00\r\nmove done: "+BASE.format(**self.base)
        else:raise AssertionError(cmd)
        self.rx.extend((line+"\r\n").encode())
        return len(data)


class Tests(unittest.TestCase):
    def setUp(self):
        self.link=Sim()
        self.ctrl=Controller(self.link,lambda *_:None)
        self.ctrl.wait=lambda _:None

    def test_units(self):
        for axis,limit in (("x",320),("z",800)):
            for sign in (-1,1):
                for value in ("0.01","0.25","0.251","1","3.5","10"):
                    plan=make_plan(axis,sign,value)
                    pulses=int(plan.command.split()[-1])
                    self.assertEqual(pulses,round(plan.value*3200))
                    self.assertEqual(plan.continuous,abs(pulses)>limit)
        for i in ("0","-1","nan","1e5","1\nstop","10.001"):
            with self.assertRaises(ValueError):make_plan("x",1,i)
        for kind,value in (("turn",1),("turn",91),("absolute",31),("yaw",181),("side",.25)):
            with self.assertRaises(ValueError):make_plan(kind,1,value)
        for rpm in (9,121,10.5):
            with self.assertRaises(ValueError):make_plan("forward",1,5,rpm)

    def test_no_legacy_fallback(self):
        for axis in ("x", "z", "yaw"):
            with self.assertRaisesRegex(ProtocolError,"连续运动"):
                self.ctrl.execute(make_plan(axis,1,5))
        self.assertTrue(set(self.link.sent) <= {"help","arm status","status"})

    def test_single_target_mock_only(self):
        self.link.continuous=True
        for axis in ("x","z"):
            for sign in (-1,1):
                self.link.sent.clear()
                self.assertEqual(self.ctrl.execute(make_plan(axis,sign,5)),5*sign)
                actions=[s for s in self.link.sent if s not in ("arm status","arm watch","status","help")]
                self.assertEqual(actions,[f"arm run {axis} {16000*sign}"])

    def test_feedback(self):
        for kind,sign in (("x",1),("z",-1)):
            self.assertAlmostEqual(self.ctrl.execute(make_plan(kind,sign,.1)),sign*.1,delta=5/65536)
        for sign in (-1,1):
            self.ctrl.execute(make_plan("grip",sign,0))
        self.ctrl.execute(make_plan("yaw",-1,"2.5"))
        self.assertAlmostEqual(self.link.arm["yaw"],171.28)
        with self.assertRaises(ProtocolError):self.ctrl.execute(make_plan("absolute",1,1))
        self.link.arm["yaw"]=1
        self.ctrl.execute(make_plan("absolute",-1,4))
        self.assertEqual(self.link.arm["yaw"],-4)

    def test_drive(self):
        for kind,sign,cmd in [("forward",1,"move 5 0"),("forward",-1,"move -5 0"),
                              ("side",1,"move 0 5"),("side",-1,"move 0 -5"),
                              ("turn",1,"turn 5"),("turn",-1,"turn -5")]:
            self.ctrl.execute(make_plan(kind,sign,5))
            self.assertEqual(self.link.sent[-2],cmd)
        self.assertEqual(parse_base("turn target_yaw=-45.00 actual_yaw=-20.00 error=25.00 deg").state,1)

    def test_wrong_protocol(self):
        for text in ("yaw zero=1","ERR: failed",""):
            with self.assertRaises(ProtocolError):parse_arm(text)
        self.link.base["state"]=1
        with self.assertRaises(ProtocolError):self.ctrl.execute(make_plan("z",1,1))
        self.assertEqual(self.link.sent,["arm status","status","help"])

    def test_cancel_or_fault(self):
        for fault in ("hold","abort","reverse"):
            sim=Sim()
            sim.fault=fault
            w=Worker("mock",Queue(),lambda port:sim)
            w.start()
            try:
                w.commands.put(make_plan("z",-1,.1))
                start=time.monotonic()
                while "stop" not in sim.sent and time.monotonic()-start<2:
                    if fault=="hold" and sim.issued:w.stop_signal.set()
                    time.sleep(.01)
                self.assertIn("stop",sim.sent)
                self.assertEqual(sum(x.startswith("arm z ") for x in sim.sent),1)
            finally:
                w.closing.set()
                w.join(1)

    def test_measurement(self):
        with TemporaryDirectory() as td:
            p=Path(td)/"test.csv"
            self.assertEqual(save_record(("now","z",-2,-2),"16",p),8)
            self.assertEqual(len(list(csv.reader(p.read_text("utf-8-sig").splitlines()))),2)


if __name__=="__main__":
    unittest.main()

