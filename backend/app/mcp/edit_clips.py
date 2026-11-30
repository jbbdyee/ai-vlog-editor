"""TODO 44-2: make a short check clip of chosen cuts and look at what came out.

ffmpeg reads the cut ranges straight from the running server's 720p preview
(TODO 35), or the original when a preview is missing, and writes only into a
fresh folder under the temp directory. Nothing is saved to the project.
"""
from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time

WORK_DIR_ENV = "CUTORY_EDIT_TOOLS_WORK_DIR"
WIDTH, HEIGHT, FPS = 1280, 720, 30
PHOTO_WIDTH = 640
STEP_TIMEOUT = 300

_MEAN = re.compile(r"mean_volume:\s*(-?[\d.]+|-inf) dB")
_MAX = re.compile(r"max_volume:\s*(-?[\d.]+|-inf) dB")


class ClipError(RuntimeError):
    pass


@dataclass(frozen=True)
class Loudness:
    mean_db: float | None  # None = no sound at all
    max_db: float | None


def work_dir_from_environment(environment: dict[str, str] | None = None) -> Path:
    values = os.environ if environment is None else environment
    return Path(values.get(WORK_DIR_ENV) or Path(tempfile.gettempdir()) / "cutory-edit-check")


def find_ffmpeg() -> str:
    found = shutil.which("ffmpeg")
    if found:
        return found
    repo = Path(__file__).resolve().parents[3]
    for candidate in sorted((repo / ".venv" / "ffmpeg").glob("*/bin/ffmpeg.exe")):
        return str(candidate)
    raise ClipError("ffmpeg를 찾지 못했습니다.")


class FfmpegClips:
    """The ffmpeg steps; tests swap this class for a fake."""

    def __init__(self, ffmpeg: str | None = None) -> None:
        self._ffmpeg = ffmpeg

    def _run(self, args: list[str], capture_stdout: bool = False) -> subprocess.CompletedProcess:
        command = [self._ffmpeg or find_ffmpeg(), "-hide_banner", "-nostdin", *args]
        try:
            return subprocess.run(command, check=True, capture_output=True, timeout=STEP_TIMEOUT)
        except (OSError, subprocess.SubprocessError) as error:
            raise ClipError("ffmpeg가 실패했습니다.") from error

    def cut(self, url: str, start: float, length: float, target: Path) -> None:
        frame = (f"scale={WIDTH}:{HEIGHT}:force_original_aspect_ratio=decrease,"
                 f"pad={WIDTH}:{HEIGHT}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps={FPS}")
        self._run(["-loglevel", "error", "-y", "-ss", f"{start:.3f}", "-t", f"{length:.3f}", "-i", url,
                   "-map", "0:v:0", "-map", "0:a:0?", "-vf", frame, "-c:v", "libx264", "-preset", "veryfast",
                   "-crf", "26", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "96k", "-ar", "48000", "-ac", "2",
                   str(target)])

    def join(self, parts: list[Path], target: Path) -> None:
        listing = target.with_suffix(".txt")
        listing.write_text("".join(f"file '{part.as_posix()}'\n" for part in parts), encoding="utf-8")
        self._run(["-loglevel", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(listing),
                   "-c", "copy", "-movflags", "+faststart", str(target)])

    def loudness(self, clip: Path) -> Loudness:
        done = self._run(["-i", str(clip), "-map", "0:a:0?", "-af", "volumedetect", "-f", "null", "-"])
        text = done.stderr.decode("utf-8", "replace")
        return Loudness(_db(_MEAN, text), _db(_MAX, text))

    def photo(self, clip: Path, at: float) -> bytes:
        done = self._run(["-loglevel", "error", "-ss", f"{at:.3f}", "-i", str(clip), "-frames:v", "1",
                          "-vf", f"scale={PHOTO_WIDTH}:-2", "-q:v", "4", "-f", "image2pipe", "-c:v", "mjpeg", "-"])
        if not done.stdout:
            raise ClipError("사진을 뽑지 못했습니다.")
        return done.stdout


def _db(pattern: re.Pattern, text: str) -> float | None:
    found = pattern.search(text)
    if not found or found.group(1) == "-inf":
        return None
    return float(found.group(1))


def new_run_folder(root: Path, project_id: str) -> Path:
    folder = root / project_id / time.strftime("%Y%m%d-%H%M%S")
    suffix = 1
    while folder.exists():
        suffix += 1
        folder = folder.with_name(f"{folder.name.split('_')[0]}_{suffix}")
    folder.mkdir(parents=True)
    return folder


def sound_notes(loud: list[Loudness]) -> list[list[str]]:
    """Plain warnings per cut: no sound, very quiet, peaks near clipping, a big jump from the cut before."""
    notes: list[list[str]] = []
    for index, value in enumerate(loud):
        mine: list[str] = []
        if value.mean_db is None:
            mine.append("소리 없음")
        else:
            if value.mean_db < -40:
                mine.append("아주 조용함")
            if value.max_db is not None and value.max_db > -1.0:
                mine.append("소리가 찢어질 만큼 큼")
            before = loud[index - 1].mean_db if index else None
            if before is not None and abs(value.mean_db - before) >= 10:
                mine.append(f"앞 컷보다 {abs(value.mean_db - before):.0f}dB {'큼' if value.mean_db > before else '작음'}")
        notes.append(mine)
    return notes
