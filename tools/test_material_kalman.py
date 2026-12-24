"""在 tools 下运行，不用相机或训练权重。"""
from dataclasses import replace
from pathlib import Path
import tempfile
import unittest

import numpy as np

from material_detector import Detection
from material_kalman import CenterTracker, KalmanSettings
from material_yolo import DEFAULT_CONFIG, load_config, save_kalman


def obj(u, color="red"):
    return Detection(color, color, (float(u), 150.), (38., 40.), 0., .95, (0, 0, 255))


class CenterTests(unittest.TestCase):
    def setUp(self):
        self.tracker = CenterTracker()

    def frame(self, index, *objects):
        return self.tracker.update(objects, (480, 640), index / 30.)

    def test_jitter_and_speed(self):
        x = 300 + np.random.default_rng(42).normal(size=300)
        vals = [self.frame(i, obj(u))[0] for i, u in enumerate(x)]
        self.assertEqual(vals[0].center, vals[0].raw_center)
        self.assertTrue(all(o.raw_center == (u, 150.) for o, u in zip(vals, x)))
        self.assertLess(np.std([o.center[0] for o in vals[10:]]), np.std(x[10:]) * .85)
        self.tracker.reset()
        for i in range(50):
            o = self.frame(i, obj(100+4*i))[0]
        self.assertAlmostEqual(o.center[0], 296., places=2)

    def test_association_and_misses(self):
        self.frame(0, obj(50), obj(150), obj(50, "blue"))
        a, b, c = self.frame(1, obj(149), obj(53, "blue"), obj(51))
        self.assertEqual([a.track_id,b.track_id,c.track_id], [2,1,1])
        self.assertGreater(b.center[0], c.center[0])
        self.assertEqual(self.frame(2), [])
        self.assertEqual(self.frame(3, obj(148))[0].track_id, 2)
        self.assertEqual(self.frame(4, obj(420))[0].center, (420., 150.))
        for i in range(5,9):
            self.assertEqual(self.frame(i), [])
        self.assertEqual(self.frame(9, obj(421))[0].center, (421., 150.))
        self.assertEqual(self.frame(30, obj(427))[0].center, (427., 150.))

    def test_reset_and_disable(self):
        self.frame(0, obj(50))
        self.frame(1, obj(51))
        self.assertEqual(self.frame(0, obj(55))[0].center, (55., 150.))
        resized = self.tracker.update([obj(56)], (720,1280), 1/30)[0]
        self.assertEqual(resized.center, (56.,150.))
        self.tracker.configure(KalmanSettings(enabled=False))
        for i in range(5):
            o = self.frame(i, obj(50+i*5))[0]
            self.assertEqual(o.raw_center,o.center)
            self.assertIsNone(o.track_id)
        self.tracker.configure(KalmanSettings())
        self.assertEqual(self.frame(6, obj(81))[0].center, (81.,150.))

    def test_controls(self):
        for value in (0, -1, float("inf"), float("nan")):
            with self.assertRaises(ValueError):
                KalmanSettings(r=value)
        def step(q,r):
            self.tracker.configure(KalmanSettings(q=q,r=r))
            for i in range(60):
                self.frame(i,obj(200))
            return self.frame(60,obj(205))[0].center[0]
        self.assertGreater(step(1.,1.), step(.01,1.))
        self.assertGreater(step(.08,.1), step(.08,5.))
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'test.json'
            path.write_bytes(DEFAULT_CONFIG.read_bytes())
            before=load_config(path)
            new=replace(before['kalman'],q=.035,r=4.)
            save_kalman(path,new)
            self.assertEqual(load_config(path),dict(before,kalman=new))


if __name__ == "__main__":
    unittest.main()

