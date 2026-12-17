import tempfile
import unittest
from pathlib import Path

import numpy as np

from backend.app.services import face_taste as ft


def _samples(count=200, seed=0):
    """Liked frames lean along axis 0, the rest along axis 1 (plus noise), in 128 dimensions."""
    rng = np.random.default_rng(seed)
    rows = []
    for i in range(count):
        like = i % 3 == 0
        vector = rng.normal(0, 0.3, 128)
        vector[0 if like else 1] += 2.0
        rows.append({"emb": vector.tolist(), "like": like})
    return rows


def _model(good_at=1.0, bad_at=-1.0):
    weights = np.zeros(128)
    weights[0] = 1.0
    return ft.TasteModel(weights, 0.0, good_at, bad_at, 10, 5, "now")


class Faces:
    """One 'face' per frame whose print is given per call; it is tall and sharp unless told otherwise."""

    def __init__(self, vectors, height=0.5):
        self.vectors = list(vectors)
        self.height = height

    def detect(self, image):
        h = image.shape[0]
        return np.array([[10, 10, 40, h * self.height] + [0] * 10 + [0.9]], np.float32)

    def embed(self, image, face):
        return np.asarray(self.vectors.pop(0), np.float32)


def _frame(sharp=True):
    frame = np.zeros((100, 100, 3), np.uint8)
    if sharp:
        frame[::2, :, :] = 255  # stripes = a lot of edges
    return frame


def _vec(first, me=True):
    v = np.zeros(128, np.float32)
    v[0] = first
    v[2] = 1.0 if me else 0.0
    v[3] = 0.0 if me else 1.0
    return v


ME = np.zeros((1, 128), np.float32)
ME[0, 2] = 1.0


class TrainTest(unittest.TestCase):
    def test_learns_liked_direction_and_sets_lines(self):
        model = ft.train(_samples())
        liked = np.zeros(128)
        liked[0] = 1
        other = np.zeros(128)
        other[1] = 1
        self.assertGreater(model.score(liked[None])[0], model.score(other[None])[0])
        self.assertGreater(model.good_at, model.bad_at)
        self.assertEqual(model.samples, 200)

    def test_too_few_marks(self):
        with self.assertRaises(ft.FaceTasteError):
            ft.train(_samples(20))

    def test_save_and_load(self):
        with tempfile.TemporaryDirectory() as folder:
            model = ft.train(_samples())
            ft.save_model(Path(folder), model)
            again = ft.load_model(Path(folder))
            self.assertAlmostEqual(again.good_at, model.good_at)
            self.assertEqual(again.likes, model.likes)
            self.assertIsNone(ft.load_model(Path(folder) / "none"))


class LookTest(unittest.TestCase):
    def test_grades(self):
        model = _model()
        cases = [(_vec(2.0), True, "good"), (_vec(-2.0), True, "bad"), (_vec(0.0), True, "mid"),
                 (_vec(2.0), False, "blur"), (_vec(2.0, me=False), True, "none")]
        for vector, sharp, grade in cases:
            look = ft.look_at(_frame(sharp), 1.0, ME, Faces([vector]), model)
            self.assertEqual(look.grade, grade, (vector[:4], sharp))

    def test_small_face_is_not_looked_at(self):
        look = ft.look_at(_frame(), 0.0, ME, Faces([_vec(2.0)], height=0.05), _model())
        self.assertEqual(look.grade, "none")


class CacheTest(unittest.TestCase):
    def test_looks_once_then_reuses_until_trained_again(self):
        calls = []

        def fake_clip(video, start, end, prints, models, model, **kw):
            calls.append((start, end))
            count = int(round((end - start) / ft.STEP_SECONDS))
            return [ft.Look(start + i * ft.STEP_SECONDS, "good", 1.5, 99.0) for i in range(count)]

        original = ft.look_at_clip
        ft.look_at_clip = fake_clip
        try:
            with tempfile.TemporaryDirectory() as folder:
                cache = Path(folder) / "p" / "face_looks" / "s.json"
                first = ft.cached_looks(cache, Path("v.mp4"), 10.1, 12.0, ME, None, _model())
                self.assertEqual([l.at for l in first], [10.0, 10.5, 11.0, 11.5])
                self.assertEqual(calls, [(10.0, 12.0)])
                ft.cached_looks(cache, Path("v.mp4"), 10.5, 11.5, ME, None, _model())
                self.assertEqual(len(calls), 1)  # all kept
                ft.cached_looks(cache, Path("v.mp4"), 11.0, 13.0, ME, None, _model())
                self.assertEqual(calls[-1], (12.0, 13.0))  # only the new part
                retrained = ft.TasteModel(_model().weights, 0.0, 1.0, -1.0, 10, 5, "later")
                ft.cached_looks(cache, Path("v.mp4"), 10.0, 11.0, ME, None, retrained)
                self.assertEqual(calls[-1], (10.0, 11.0))
        finally:
            ft.look_at_clip = original


class SummaryTest(unittest.TestCase):
    def test_stretches_and_summary(self):
        grades = ["bad", "bad", "good", "good", "good", "none", "blur"]
        looks = [ft.Look(10 + i * 0.5, g) for i, g in enumerate(grades)]
        self.assertEqual(ft.stretches(looks)[0], ft.Stretch("bad", 10.0, 11.0))
        self.assertEqual(ft.summary(looks), "좋음 11.0~12.5초 · 별로 10.0~11.0초 · 흐림 13.0~13.5초")

    def test_no_face(self):
        self.assertEqual(ft.summary([ft.Look(0, "none")]), "얼굴 없음")
        self.assertEqual(ft.summary([]), "-")


if __name__ == "__main__":
    unittest.main()
