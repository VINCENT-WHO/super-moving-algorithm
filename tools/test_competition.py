import unittest
import itertools
from types import SimpleNamespace
import numpy as np
import cv2

from competition_vision import (Aligner, Vision, Result, load_settings, calibrate, servo_step,
                                geometry, orient, materials)
from competition_flow import Mission, Pose, target
from competition_task import parse_task, QRScanner
from competition_rings import find_rings
from material_detector import Detection
from material_kalman import CenterTracker

CODE = "156+123+516+231"


def marker(n):
    im = np.full((220,220,3),245,np.uint8)
    for r in (49,54,61,71,81,91):
        cv2.circle(im,(110,110),r,(20,20,20),2,cv2.LINE_AA)
    if n:
        cv2.putText(im,str(n),(90,138),0,2.1,(0,0,0),5,cv2.LINE_AA)
    return im


def item(x=320,y=240,color="red"):
    return Detection(color,color,(x,y),(55.,60.),0,.95,(20,80,220))


class TestVision(unittest.TestCase):
    def setUp(self):
        self.cfg = load_settings()

    def test_codes(self):
        self.assertEqual([j.ring for j in parse_task("452+321+254+312")[-3:]],[1,2,3])
        self.assertEqual(len(parse_task("236+213")),12)
        for code in ["112+321","123+456","123+231+125+123","123+123+123","123+112","765+123"]:
            with self.assertRaises(ValueError):
                parse_task(code)
        for a,b in itertools.product(itertools.permutations("256"),itertools.permutations("123")):
            jobs = parse_task("652+213+"+"".join(a)+"+"+"".join(b))
            self.assertEqual({j.color:j.ring for j in jobs[-3:]},{"cyan":2,"black":1,"yellow":3})

    def test_qr(self):
        scanner = QRScanner()
        for code in ("156+123",CODE):
            scanner.reset()
            q = cv2.QRCodeEncoder_create().encode(code)
            im = cv2.cvtColor(cv2.resize(q,None,fx=8,fy=8,interpolation=0),cv2.COLOR_GRAY2BGR)
            self.assertFalse(scanner.scan(im)[0])
            self.assertEqual(scanner.scan(cv2.flip(im,-1))[0],code)

    def test_rings(self):
        for n,a in itertools.product((1,2,3),range(0,360,30)):
            im = cv2.warpAffine(marker(n),cv2.getRotationMatrix2D((110,110),a,1),(220,220),
                                borderValue=(240,240,240))
            rings = find_rings(cv2.resize(im,(170,138)))
            self.assertEqual([r.digit for r in rings],[n])
            self.assertLess(np.linalg.norm(np.array(rings[0].center)-(85,69)),2)
        self.assertFalse(any(r.digit for r in find_rings(marker(None))))
        self.assertFalse(find_rings(np.zeros_like(marker(1))))

    def test_printed_digits(self):
        from PIL import Image,ImageDraw,ImageFont
        from pathlib import Path
        import os
        directory = Path(os.environ.get("WINDIR","C:/Windows"))/"Fonts"
        checked = 0
        for font in ["arial.ttf","arialbd.ttf","msyh.ttc","simhei.ttf","simsun.ttc","calibri.ttf","times.ttf"]:
            path = directory/font
            if not path.is_file():
                continue
            for d in "123":
                image = Image.fromarray(marker(None))
                ImageDraw.Draw(image).text((110,108),d,anchor="mm",
                                           font=ImageFont.truetype(str(path),76),fill=(20,20,20))
                for angle in range(0,360,30):
                    m = cv2.getRotationMatrix2D((110,110),angle,1)
                    f = cv2.warpAffine(np.asarray(image),m,(220,220),borderValue=(245,245,245))
                    rings = find_rings(cv2.resize(f,(160,130)))
                    self.assertEqual([r.digit for r in rings if r.digit and r.score>=.79],
                                     [int(d)],(font,d,angle))
                    checked += 1
        if not checked:
            self.skipTest("未安装所测 Windows 字体")

    def test_roi(self):
        self.cfg.update(roi=[.25,.25,.75,.75],context_px=0,offset_px=[10,-6])
        pic = np.zeros((480,640,3),np.uint8)
        pic[3,4] = 255
        self.assertEqual(orient(pic,self.cfg)[476,635,0],255)
        model = SimpleNamespace(tracker=CenterTracker(),detect_raw=lambda f,imgsz:[item(170,114)])
        out = materials(model,pic,self.cfg,0)
        self.assertEqual(out[0].center,(330,234))
        self.assertEqual(out[0].center,geometry(pic.shape,self.cfg)[1])

    def test_track(self):
        tracker = CenterTracker()
        align = Aligner(self.cfg)
        for k in range(10):
            o=tracker.update([item(300+2*k)],(480,640),k/30,lead_ms=60)[0]
        self.assertGreater(o.predicted[0],o.center[0]+3)
        for i in range(5):
            a = align.update([item()],"red",(480,640),i/30)
        self.assertTrue(a.ready)
        for bad in ([],[item(),item()],[item(color="green")]):
            self.assertIsNone(align.update(bad,"red",(480,640),.3))
        self.assertFalse(align.update([item()],"red",(480,640),.4).ready)

    def test_servo(self):
        j = calibrate([320,240],[310,242],[321,250],1,.1)
        a = Aligner(self.cfg).update([item(329,228)],"red",(480,640),0)
        d = servo_step(a,j,[3,.1])
        np.testing.assert_allclose(np.array(j)@d,[-5.4,7.2])
        with self.assertRaises(ValueError):
            calibrate([0,0],[2,3],[4,6],1,.1)

    def test_mission(self):
        cfg = self.cfg
        cfg["poses"].update(turn=[20,1],slots=[[2,2,2],[3,3,3],[4,4,4]],
                            safe_z=4,pick_z=2,process_z=1,store_z=1,stack_z=2,retrieve_z=1)
        m = Mission(CODE,cfg)
        p = Pose(12,2.5,3)
        for i in range(24):
            j = m.job
            m.parked(j.station,i,0)
            mode,goal = m.vision_key
            obj = SimpleNamespace(center=(320,240),digit=goal,score=.99) if j.uses_ring else item(color=goal)
            align = Aligner(cfg)
            for k in range(5):
                a = align.update([obj],goal,(480,640),k/30)
            r = Result(None,[],a,"","",1,(mode,goal,m.frame_token))
            self.assertIsNone(m.observe(r,p,i,now=2))
            action = m.observe(r,p,i,now=1.02)
            self.assertEqual(m.memory,p)
            trace = []
            while action:
                self.assertIsNone(m.next_action())
                trace.append((action.operation,action.value))
                m.confirm(action,i,True)
                action = m.next_action()
            self.assertEqual(m.state,"verify")
            self.assertEqual(trace[-2],("yaw_x",p.xy))
            if not j.to_car:
                self.assertEqual(trace[8],("yaw_x",p.xy))
            m.verify(i,True)
        self.assertEqual(m.state,"done")

    def test_bridge(self):
        from competition_bridge import convert, show_task
        from competition_flow import Action
        p = Pose(170,1,3)
        bounds = dict(yaw=[100,210],x=[-7,3],z=[-4,6])
        for op,val,expected in [
            ("yaw_x",(165,-4),["arm rotate -5","arm run x 16000"]),
            ("relative_yaw_x",(-1,.05),["arm dyaw -1","arm x 160"]),
            ("z",4,["arm run z -3200"]),
            ("grip","close",["arm grip close"]),
        ]:
            self.assertEqual([k.command for k in convert(Action(op,val,1),p,bounds)],expected)
        with self.assertRaises(ValueError):
            convert(Action("z",7,1),p,bounds)
        self.assertEqual(show_task(SimpleNamespace(exchange=lambda a,b:a),CODE),"display "+CODE)

    def test_moved(self):
        m = Mission(CODE)
        m.parked("raw",1)
        with self.assertRaises(RuntimeError):
            m.require_park(2)
        self.assertEqual(m.state,"halt")


if __name__=="__main__":
    unittest.main()
