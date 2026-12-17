"""Face taste: where in a clip my face looks the way I like it, where it does not, and where it is blurry.

What the experiments showed (2026-12-17, TODO.md "다시 고르기 시험"):
- Which second to use is a steady taste: a face-print score trained on other days found the seconds I liked
  on 해남 (0.73) and on unseen videos (0.80).
- Inside one second, "the single prettiest frame" changes from day to day (I re-picked 3 of 6), but the frames I
  call okay stay okay (24 of 26). So this only marks surely good / bad / blurry stretches, never "the best frame".
- Blur was the strongest single sign on my own 해남 picks (0.84), so a blurry face is marked on its own.

Files (git-ignored, personal, shared by every project):
  outputs/me/face/taste_samples.json   my likes: one SFace print (128) per frame + like/not, from the picking pages
  outputs/me/face/face_taste.json      the trained weights and the good/bad lines

Run `python -m backend.app.services.face_taste train` after adding new likes.
"""

from __future__ import annotations

import json
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, Sequence

import numpy as np

from backend.app.services.face_mosaic import FaceModels, _even, _probe

SAMPLES_NAME = "taste_samples.json"
MODEL_NAME = "face_taste.json"
STEP_SECONDS = 0.5  # one look every half second (the picking pages and the 해남 test used this)
FRAME_LONG_SIDE = 960  # experiment scale
MIN_FACE_HEIGHT = 0.12  # smaller faces were left out of every experiment
LOOKS_LIKE_ME = 0.40  # similarity to my registered faces; scoring only, hiding faces keeps face_mosaic.SIM_ME
GOOD_SHARE = 0.30  # top 30% of training scores = 좋음
BAD_SHARE = 0.30  # bottom 30% = 별로
BLURRY_BELOW = 58.0  # face sharpness (Laplacian variance of the face box); 20th percentile of 3,959 해남 looks
PENALTY = 1.0
STEPS = 600

GRADES = {"good": "좋음", "mid": "보통", "bad": "별로", "blur": "흐림", "none": "얼굴 없음"}


class FaceTasteError(RuntimeError):
    pass


@dataclass(frozen=True)
class TasteModel:
    weights: np.ndarray
    bias: float
    good_at: float
    bad_at: float
    samples: int
    likes: int
    trained_at: str

    def score(self, prints: np.ndarray) -> np.ndarray:
        return np.asarray(prints, np.float64) @ self.weights + self.bias


@dataclass(frozen=True)
class Look:
    at: float  # seconds in the source file
    grade: str  # good / mid / bad / blur / none
    score: float | None = None
    sharpness: float | None = None


@dataclass(frozen=True)
class Stretch:
    grade: str
    start: float
    end: float


# ---------- training ----------

def _unit(rows: np.ndarray) -> np.ndarray:
    norms = np.linalg.norm(rows, axis=1, keepdims=True)
    return rows / np.where(norms > 0, norms, 1)


def fit(prints: np.ndarray, likes: np.ndarray, penalty: float = PENALTY, steps: int = STEPS) -> tuple[np.ndarray, float]:
    """Logistic regression with liked frames weighted up to balance them (same as the experiments)."""
    x = np.asarray(prints, np.float64)
    y = np.asarray(likes, np.float64)
    share = max(float(y.mean()), 1e-3)
    weight_of_like = (1 - share) / share
    w = np.zeros(x.shape[1])
    b = 0.0
    for _ in range(steps):
        p = 1 / (1 + np.exp(-(x @ w + b)))
        g = (p - y) * np.where(y > 0, weight_of_like, 1)
        w -= 0.5 * (x.T @ g / len(y) + penalty * 0.01 * w)
        b -= 0.5 * float(g.mean())
    return w, b


def train(samples: Sequence[dict]) -> TasteModel:
    rows = [s for s in samples if s.get("emb") and len(s["emb"]) == 128]
    likes = np.array([bool(s.get("like")) for s in rows])
    if len(rows) < 50 or likes.sum() < 10 or (~likes).sum() < 10:
        raise FaceTasteError("좋아/별로 표시가 너무 적어서 배울 수 없습니다 (각각 10장 이상 필요).")
    prints = _unit(np.array([s["emb"] for s in rows], np.float64))
    w, b = fit(prints, likes)
    scores = prints @ w + b
    return TasteModel(
        weights=w, bias=b,
        good_at=float(np.quantile(scores, 1 - GOOD_SHARE)), bad_at=float(np.quantile(scores, BAD_SHARE)),
        samples=len(rows), likes=int(likes.sum()),
        trained_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
    )


def save_model(directory: Path, model: TasteModel) -> Path:
    path = Path(directory) / MODEL_NAME
    data = {"weights": [round(float(v), 6) for v in model.weights], "bias": model.bias, "good_at": model.good_at,
            "bad_at": model.bad_at, "samples": model.samples, "likes": model.likes, "trained_at": model.trained_at}
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(data), encoding="utf-8")
    temporary.replace(path)
    return path


def load_model(directory: Path) -> TasteModel | None:
    path = Path(directory) / MODEL_NAME
    if not path.is_file():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    return TasteModel(np.asarray(data["weights"], np.float64), float(data["bias"]), float(data["good_at"]),
                      float(data["bad_at"]), int(data["samples"]), int(data["likes"]), str(data["trained_at"]))


def load_samples(directory: Path) -> list[dict]:
    path = Path(directory) / SAMPLES_NAME
    if not path.is_file():
        return []
    return list(json.loads(path.read_text(encoding="utf-8")).get("samples", []))


# ---------- looking at frames ----------

def sharpness(gray_face: np.ndarray) -> float:
    import cv2

    return float(cv2.Laplacian(gray_face, cv2.CV_64F).var()) if gray_face.size else 0.0


def grade_of(score: float | None, sharp: float | None, model: TasteModel) -> str:
    if score is None:
        return "none"
    if sharp is not None and sharp < BLURRY_BELOW:
        return "blur"
    if score >= model.good_at:
        return "good"
    if score <= model.bad_at:
        return "bad"
    return "mid"


def look_at(frame: np.ndarray, at: float, my_prints: np.ndarray, models: FaceModels, model: TasteModel) -> Look:
    """Find my face in one frame (the face most like my registered faces) and grade it."""
    import cv2

    height = frame.shape[0]
    best = None
    for face in models.detect(frame):
        if face[3] / height < MIN_FACE_HEIGHT:
            continue
        vector = models.embed(frame, face)
        similarity = float(np.max(my_prints @ vector))
        if similarity >= LOOKS_LIKE_ME and (best is None or similarity > best[0]):
            best = (similarity, face, vector)
    if best is None:
        return Look(at, "none")
    _, face, vector = best
    x, y, w, h = (int(v) for v in face[:4])
    gray = cv2.cvtColor(frame[max(0, y):y + h, max(0, x):x + w], cv2.COLOR_BGR2GRAY)
    score = float(model.score(vector[None, :])[0])
    sharp = sharpness(gray)
    return Look(at, grade_of(score, sharp, model), round(score, 3), round(sharp, 1))


def read_frames(video: Path, start: float, end: float, *, ffmpeg: str = "ffmpeg",
                ffprobe: str = "ffprobe") -> Iterable[tuple[float, np.ndarray]]:
    """Frames every STEP_SECONDS between start and end, long side FRAME_LONG_SIDE, read with ffmpeg."""
    width, height, _, _ = _probe(Path(video), ffprobe)
    scale = FRAME_LONG_SIDE / max(width, height)
    w, h = _even(width * scale), _even(height * scale)
    command = [ffmpeg, "-v", "error", "-ss", f"{max(0.0, start):.3f}", "-t", f"{max(0.1, end - start):.3f}",
               "-i", str(video), "-vf", f"fps={1 / STEP_SECONDS:g},scale={w}:{h}", "-f", "rawvideo",
               "-pix_fmt", "bgr24", "-"]
    raw = subprocess.run(command, capture_output=True, check=False).stdout
    size = w * h * 3
    for index in range(len(raw) // size):
        frame = np.frombuffer(raw[index * size:(index + 1) * size], np.uint8).reshape(h, w, 3)
        yield start + index * STEP_SECONDS, np.ascontiguousarray(frame)


def look_at_clip(video: Path, start: float, end: float, my_prints: np.ndarray, models: FaceModels,
                 model: TasteModel, *, ffmpeg: str = "ffmpeg", ffprobe: str = "ffprobe") -> list[Look]:
    return [look_at(frame, at, my_prints, models, model)
            for at, frame in read_frames(video, start, end, ffmpeg=ffmpeg, ffprobe=ffprobe)]


def _grid(seconds: float) -> float:
    return round(round(seconds / STEP_SECONDS) * STEP_SECONDS, 2)


def cached_looks(cache_file: Path, video: Path, start: float, end: float, my_prints: np.ndarray,
                 models: FaceModels, model: TasteModel, *, ffmpeg: str = "ffmpeg",
                 ffprobe: str = "ffprobe") -> list[Look]:
    """Looks on the half-second grid between start and end; a look made once is kept per source file
    (outputs/projects/<id>/face_looks/<source_id>.json) until the taste is trained again."""
    start, end = _grid(start), max(_grid(start) + STEP_SECONDS, _grid(end))
    wanted = [round(start + i * STEP_SECONDS, 2) for i in range(int(round((end - start) / STEP_SECONDS)))]
    known: dict[str, list] = {}
    if cache_file.is_file():
        data = json.loads(cache_file.read_text(encoding="utf-8"))
        if data.get("trained_at") == model.trained_at:
            known = data.get("looks", {})
    missing = [t for t in wanted if f"{t:.2f}" not in known]
    if missing:
        for look in look_at_clip(video, missing[0], missing[-1] + STEP_SECONDS, my_prints, models, model,
                                 ffmpeg=ffmpeg, ffprobe=ffprobe):
            known[f"{_grid(look.at):.2f}"] = [look.grade, look.score, look.sharpness]
        for t in missing:  # past the end of the file: nothing to see
            known.setdefault(f"{t:.2f}", ["none", None, None])
        cache_file.parent.mkdir(parents=True, exist_ok=True)
        temporary = cache_file.with_suffix(".tmp")
        temporary.write_text(json.dumps({"trained_at": model.trained_at, "looks": known}), encoding="utf-8")
        temporary.replace(cache_file)
    return [Look(t, *known[f"{t:.2f}"]) for t in wanted]


# ---------- turning looks into words ----------

def stretches(looks: Sequence[Look]) -> list[Stretch]:
    """Neighbouring looks with the same grade become one stretch; each look covers STEP_SECONDS."""
    result: list[Stretch] = []
    for look in looks:
        end = round(look.at + STEP_SECONDS, 2)
        if result and result[-1].grade == look.grade and abs(result[-1].end - look.at) < 1e-6 + STEP_SECONDS / 2:
            result[-1] = Stretch(look.grade, result[-1].start, end)
        else:
            result.append(Stretch(look.grade, round(look.at, 2), end))
    return result


def summary(looks: Sequence[Look]) -> str:
    """One short line, e.g. '좋음 2.0~4.5초 · 별로 0.0~1.5초'. Stretches of my face only, longest first."""
    if not looks:
        return "-"
    faced = [s for s in stretches(looks) if s.grade != "none"]
    if not faced:
        return "얼굴 없음"
    order = {"good": 0, "bad": 1, "blur": 2, "mid": 3}
    faced.sort(key=lambda s: (order[s.grade], -(s.end - s.start)))
    return " · ".join(f"{GRADES[s.grade]} {s.start:.1f}~{s.end:.1f}초" for s in faced[:4])


def _main(argv: list[str]) -> int:
    root = Path(__file__).resolve().parents[3] / "outputs" / "me" / "face"
    if argv[:1] != ["train"]:
        print("사용법: python -m backend.app.services.face_taste train")
        return 2
    model = train(load_samples(root))
    path = save_model(root, model)
    print(f"배웠습니다: 표시 {model.samples}장 (좋아 {model.likes}) → {path}")
    return 0


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1:]))
