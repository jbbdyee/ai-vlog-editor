"""TODO 44: Cutory features as tools Claude Code can hold while it edits.

Every tool talks to the running Cutory server over HTTP (the same doors the app's
buttons use), so the server stays the only writer and nothing here opens the DB.
44-1 tools only read: no paid Claude call and no saved change can start from here.
44-2 cut_clip makes a check clip in a temp folder (the project is not changed).
44-3 save_edit / undo_edit change the plan through the server (one undo puts it back); no AI call.
"""
from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import time
from typing import Any

import httpx

from backend.app.services.sound_effects import NAMES as SOUND_NAMES
from backend.app.mcp.edit_clips import ClipError, FfmpegClips, Loudness, new_run_folder, sound_notes, work_dir_from_environment

DEFAULT_BASE_URL = "http://127.0.0.1:8000"
BASE_URL_ENV = "CUTORY_EDIT_TOOLS_BASE_URL"
MAX_PHOTO_CUTS = 30
MAX_FACE_ITEMS = 30  # one look per half second: a 6-second cut takes about 1.5 s the first time, then it is kept
MAX_PHOTOS_PER_CUT = 3
MAX_CLIP_CUTS = 20
ZOOMS = ("zoom", "push")
TEXT_KINDS = ("react", "narr")
EFFECT_PARTS = ("zoom", "texts", "sounds")


class EditToolError(RuntimeError):
    """A message Claude can read and act on (shown as the tool's error)."""


@dataclass(frozen=True)
class Photo:
    label: str
    data: bytes


def base_url_from_environment(environment: dict[str, str] | None = None) -> str:
    values = os.environ if environment is None else environment
    return (values.get(BASE_URL_ENV) or DEFAULT_BASE_URL).rstrip("/")


class CutoryEditTools:
    def __init__(self, client: httpx.Client, clips: FfmpegClips | None = None, work_dir: Path | None = None) -> None:
        self._client = client
        self._clips = clips or FfmpegClips()
        self._work_dir = work_dir or work_dir_from_environment()

    # ---- HTTP -------------------------------------------------------------
    def _get(self, path: str, **params: Any) -> Any:
        try:
            response = self._client.get(path, params=params or None)
        except httpx.HTTPError as error:
            raise EditToolError(
                f"Cutory 서버({self._client.base_url})에 닿지 않습니다. 서버가 켜져 있는지 확인하세요."
            ) from error
        if response.status_code == 404:
            raise EditToolError("프로젝트나 장면을 찾지 못했습니다. project_id를 list_projects로 다시 확인하세요.")
        if response.status_code >= 400:
            raise EditToolError(f"Cutory 서버 오류 {response.status_code}: {response.text[:300]}")
        return response

    def _json(self, path: str, **params: Any) -> Any:
        return self._get(path, **params).json()

    def _post(self, path: str, body: dict[str, Any] | None = None) -> Any:
        try:
            response = self._client.post(path, json=body or {})
        except httpx.HTTPError as error:
            raise EditToolError(f"Cutory 서버({self._client.base_url})에 닿지 않습니다.") from error
        if response.status_code >= 400:
            try:
                detail = response.json().get("detail")
            except ValueError:
                detail = None
            message = detail.get("message") if isinstance(detail, dict) else detail
            raise EditToolError(f"저장하지 못했습니다 ({response.status_code}): {message or response.text[:300]}")
        return response.json()

    # ---- tools ------------------------------------------------------------
    def list_projects(self) -> str:
        items = self._json("/projects").get("items", [])
        if not items:
            return "프로젝트가 없습니다."
        lines = ["project_id | 이름 | 원본 수 | 편집안 있음"]
        for item in items:
            lines.append(
                f"{item['project_id']} | {item['name']} | {item.get('source_count', 0)} | "
                f"{'예' if item.get('has_edit_plan') else '아니오'}"
            )
        return "\n".join(lines)

    def edit_plan(self, project_id: str) -> str:
        room = self._json(f"/projects/{project_id}/chat-edit")
        cuts = room.get("cuts", [])
        scores = self._pick_scores(project_id)
        head = (
            f"지금 편집안: 컷 {len(cuts)}개 · 전체 {_clock(room.get('total_seconds', 0.0))} · "
            f"안 쓴 장면 {len(room.get('unused', []))}개 · 되돌리기 가능 {room.get('undo_count', 0)}번"
        )
        lines = [head, "번호 | 영상 안 시각 | 길이 | 원본 파일 구간 | Claude 점수 | 대사 | 화면 | 효과"]
        for cut in cuts:
            lines.append(_cut_line(cut, scores.get(cut.get("candidate_id"))))
        return "\n".join(lines)

    def unused_scenes(self, project_id: str) -> str:
        room = self._json(f"/projects/{project_id}/chat-edit")
        unused = room.get("unused", [])
        scores = self._pick_scores(project_id)
        lines = [f"편집안에 안 들어간 장면 {len(unused)}개", "번호 | 원본 파일 구간 | 길이 | Claude 점수 | 대사"]
        for scene in unused:
            length = float(scene["end_seconds"]) - float(scene["start_seconds"])
            score = scores.get(scene.get("candidate_id"))
            lines.append(
                f"안씀{scene['number']} | {_short_name(scene['source_filename'])} "
                f"{scene['start_seconds']:.1f}~{scene['end_seconds']:.1f}초 | {length:.1f}초 | "
                f"{_score_text(score)} | {_one_line(scene.get('speech'))}"
            )
        return "\n".join(lines)

    def scene_pick_notes(self, project_id: str) -> str:
        """Claude's saved scene-pick answer (TODO 43). Reading it never calls Claude."""
        data = self._json(f"/projects/{project_id}/scene-pick")
        picked = data.get("picked")
        if not picked:
            return "저장된 Claude 장면 고르기 결과가 없습니다. (새로 부르는 건 유료라 이 도구는 하지 않습니다)"
        lines = [
            f"제목: {picked.get('title', '')}",
            f"요약: {picked.get('summary', '')}",
            f"목표 {picked.get('target_minutes')}분 · 만든 때 {picked.get('made_at', '')} · 모델 {picked.get('model', '')}",
        ]
        for index, chapter in enumerate(picked.get("chapters", []), start=1):
            lines.append(f"\n[챕터 {index}] {chapter.get('title', '')} — {chapter.get('description', '')}")
            for scene in chapter.get("scenes", []):
                lines.append(_pick_line(scene))
        left_out = picked.get("left_out", [])
        if left_out:
            lines.append(f"\n[뺀 장면 {len(left_out)}개]")
            lines.extend(_pick_line(scene) for scene in left_out)
        rules = data.get("rules") or []
        if rules:
            lines.append("\n내 규칙: " + " / ".join(rules))
        return "\n".join(lines)

    def face_check(self, project_id: str, cut_numbers: list[int], unused_numbers: list[int] | None = None) -> str:
        """Where my face looks good / bad / blurry inside each cut (and unused scene), from my face taste."""
        unused_numbers = list(unused_numbers or [])
        if not cut_numbers and not unused_numbers:
            raise EditToolError("볼 컷 번호나 안 쓴 장면 번호를 하나 이상 주세요.")
        if len(cut_numbers) + len(unused_numbers) > MAX_FACE_ITEMS:
            raise EditToolError(f"한 번에 {MAX_FACE_ITEMS}개까지 볼 수 있습니다. 나눠서 불러 주세요.")
        room = self._json(f"/projects/{project_id}/chat-edit")
        cuts = {cut["number"]: cut for cut in room.get("cuts", [])}
        unused = {scene["number"]: scene for scene in room.get("unused", [])}
        missing = [f"{n}" for n in cut_numbers if n not in cuts] + [f"안씀{n}" for n in unused_numbers if n not in unused]
        if missing:
            raise EditToolError(f"없는 번호: {', '.join(missing)}. edit_plan·unused_scenes로 번호를 다시 보세요.")
        items = [(str(n), cuts[n]) for n in cut_numbers] + [(f"안씀{n}", unused[n]) for n in unused_numbers]
        lines = ["번호 | 원본 파일 구간 | 얼굴 (원본 파일 안 초. 별로·흐림은 빼는 후보, 좋음은 참고만)"]
        for label, item in items:
            start, end = float(item["start_seconds"]), float(item["end_seconds"])
            face = self._json(f"/projects/{project_id}/sources/{item['source_video_id']}/face",
                              start=round(start, 3), end=round(end, 3))
            lines.append(f"{label} | {_short_name(item['source_filename'])} {start:.1f}~{end:.1f}초 | {face['summary']}")
        return "\n".join(lines)

    def cut_photos(self, project_id: str, cut_numbers: list[int], per_cut: int = 2) -> list[Photo | str]:
        if not cut_numbers:
            raise EditToolError("볼 컷 번호를 하나 이상 주세요.")
        if len(cut_numbers) > MAX_PHOTO_CUTS:
            raise EditToolError(f"한 번에 컷 {MAX_PHOTO_CUTS}개까지 볼 수 있습니다. 나눠서 불러 주세요.")
        per_cut = max(1, min(MAX_PHOTOS_PER_CUT, int(per_cut)))
        result: list[Photo | str] = []
        for cut in self._cuts_by_number(project_id, cut_numbers):
            number = cut["number"]
            result.append(_cut_line(cut, None))
            for at in _photo_moments(float(cut["start_seconds"]), float(cut["end_seconds"]), per_cut):
                response = self._get(
                    f"/projects/{project_id}/sources/{cut['source_video_id']}/thumb", at=round(at, 3)
                )
                result.append(Photo(label=f"{number}번 컷 · 원본 {at:.1f}초", data=response.content))
        return result

    def cut_clip(self, project_id: str, cut_numbers: list[int], photos_per_cut: int = 1) -> list[Photo | str]:
        """Join the chosen cuts into one 720p clip, then report each cut's loudness and photos from the clip."""
        if not cut_numbers:
            raise EditToolError("만들 컷 번호를 하나 이상 주세요.")
        if len(cut_numbers) > MAX_CLIP_CUTS:
            raise EditToolError(f"한 번에 컷 {MAX_CLIP_CUTS}개까지 만들 수 있습니다. 나눠서 불러 주세요.")
        photos_per_cut = max(0, min(MAX_PHOTOS_PER_CUT, int(photos_per_cut)))
        cuts = self._cuts_by_number(project_id, cut_numbers)
        began = time.monotonic()
        folder = new_run_folder(self._work_dir, project_id)
        where: dict[str, tuple[str, str]] = {}
        parts: list[Path] = []
        lengths = [float(cut["end_seconds"]) - float(cut["start_seconds"]) for cut in cuts]
        try:
            for index, cut in enumerate(cuts):
                source = str(cut["source_video_id"])
                if source not in where:
                    where[source] = self._source_url(project_id, source)
                part = folder / f"cut{index + 1:02d}_{cut['number']}.mp4"
                self._clips.cut(where[source][0], float(cut["start_seconds"]), lengths[index], part)
                parts.append(part)
            clip = folder / "check.mp4"
            self._clips.join(parts, clip)
            loud = [self._clips.loudness(part) for part in parts]
            starts = [sum(lengths[:index]) for index in range(len(cuts))]
            lines = []
            for cut, start, length, value, note in zip(cuts, starts, lengths, loud, sound_notes(loud)):
                lines.append(f"{_cut_line(cut, None)}\n   └ 확인 영상 {_clock(start)}~{_clock(start + length)} · 소리 "
                             f"{_loud_text(value)}{' · ' + ', '.join(note) if note else ''}")
            photos: list[Photo | str] = []
            for cut, part, start, length in zip(cuts, parts, starts, lengths):
                for moment in (_photo_moments(0.0, length, photos_per_cut) if photos_per_cut else []):
                    moment = min(moment, max(0.0, length - 0.05))
                    photos.append(Photo(label=f"{cut['number']}번 컷 · 확인 영상 {_clock(start + moment)}",
                                        data=self._clips.photo(part, moment)))
        except ClipError as error:
            raise EditToolError(f"확인 영상을 만들지 못했습니다: {error} (폴더 {folder})") from error
        took = time.monotonic() - began
        head = [f"확인 영상: {clip} (컷 {len(cuts)}개 · {_clock(sum(lengths))} · 만드는 데 {took:.1f}초)",
                "이 영상은 임시 폴더에만 있고 편집안은 바뀌지 않았습니다."]
        slow = sum(1 for _, kind in where.values() if kind == "원본")
        if slow:
            head.append(f"720p 미리보기가 없어 원본에서 잘라 온 파일 {slow}개(느림).")
        table = "번호 | 영상 안 시각 | 길이 | 원본 파일 구간 | 점수 | 대사 | 화면 | 효과"
        return ["\n".join(head + [table] + lines), *photos]

    def save_edit(self, project_id: str, cuts: list[dict[str, Any]], reason: str) -> str:
        """Save a whole new plan. Each item names a current cut ({"cut": 5}) or an unused scene ({"unused": 12}),
        optionally with new source "start"/"end" seconds and effect parts to change."""
        if not cuts:
            raise EditToolError("새 편집안의 컷을 하나 이상 주세요.")
        if not str(reason or "").strip():
            raise EditToolError("무엇을 왜 고쳤는지 reason에 한 줄로 적어 주세요(되돌리기 목록에 남습니다).")
        room = self._json(f"/projects/{project_id}/chat-edit")
        by_cut = {item["number"]: item for item in room.get("cuts", [])}
        by_unused = {item["number"]: item for item in room.get("unused", [])}
        clips: list[dict[str, Any]] = []
        effects: dict[str, dict[str, Any]] = {}
        for index, item in enumerate(cuts, start=1):
            if not isinstance(item, dict) or ("cut" in item) == ("unused" in item):
                raise EditToolError(f"{index}번째 항목: cut(지금 컷 번호)이나 unused(안 쓴 장면 번호) 중 하나만 주세요.")
            base = by_cut.get(item["cut"]) if "cut" in item else by_unused.get(item["unused"])
            if base is None:
                what = f"{item['cut']}번 컷" if "cut" in item else f"안씀{item['unused']}"
                raise EditToolError(f"{index}번째 항목: {what}이 없습니다. edit_plan·unused_scenes로 번호를 다시 보세요.")
            start = float(item.get("start", base["start_seconds"]))
            end = float(item.get("end", base["end_seconds"]))
            if end <= start:
                raise EditToolError(f"{index}번째 항목: end({end})가 start({start})보다 커야 합니다.")
            clips.append({"candidate_id": base["candidate_id"], "start_seconds": start, "end_seconds": end})
            parts = {part: item[part] for part in EFFECT_PARTS if part in item}
            if parts:
                _check_effects(index, parts)
                effects.setdefault(base["candidate_id"], {}).update(parts)
        after = self._post(f"/projects/{project_id}/chat-edit/tool-edit",
                           {"clips": clips, "effects": effects or None, "label": reason})
        return (f"저장했습니다: 컷 {len(after.get('cuts', []))}개 · 전체 {_clock(after.get('total_seconds', 0.0))} · "
                f"효과 바꾼 컷 {len(effects)}개. 앱 편집실의 ↶ 또는 undo_edit 한 번으로 이전 편집안과 효과가 돌아옵니다.")

    def undo_edit(self, project_id: str) -> str:
        after = self._post(f"/projects/{project_id}/chat-edit/undo")
        return (f"되돌렸습니다: 컷 {len(after.get('cuts', []))}개 · 전체 {_clock(after.get('total_seconds', 0.0))} · "
                f"더 되돌리기 가능 {after.get('undo_count', 0)}번")

    # ---- helpers ----------------------------------------------------------
    def _cuts_by_number(self, project_id: str, cut_numbers: list[int]) -> list[dict[str, Any]]:
        room = self._json(f"/projects/{project_id}/chat-edit")
        by_number = {cut["number"]: cut for cut in room.get("cuts", [])}
        missing = [number for number in cut_numbers if number not in by_number]
        if missing:
            raise EditToolError(f"없는 컷 번호: {missing}. 컷은 1~{len(by_number)}번입니다.")
        return [by_number[number] for number in cut_numbers]

    def _source_url(self, project_id: str, source_id: str) -> tuple[str, str]:
        """The light 720p preview when it is made, otherwise the original (both from the server)."""
        for path, kind in ((f"/projects/{project_id}/sources/{source_id}/preview", "미리보기"),
                           (f"/projects/{project_id}/sources/{source_id}/media", "원본")):
            try:
                with self._client.stream("GET", path) as response:
                    ok = response.status_code == 200
            except httpx.HTTPError as error:
                raise EditToolError(f"Cutory 서버({self._client.base_url})에 닿지 않습니다.") from error
            if ok:
                return str(self._client.base_url.join(path)), kind
        raise EditToolError(f"원본 영상 {source_id}을(를) 서버에서 열 수 없습니다.")

    def _pick_scores(self, project_id: str) -> dict[str, int]:
        try:
            picked = self._json(f"/projects/{project_id}/scene-pick").get("picked") or {}
        except EditToolError:
            return {}
        scores: dict[str, int] = {}
        for chapter in picked.get("chapters", []):
            for scene in chapter.get("scenes", []):
                scores[scene["candidate_id"]] = int(scene.get("score", 0))
        for scene in picked.get("left_out", []):
            scores.setdefault(scene["candidate_id"], int(scene.get("score", 0)))
        return scores


def _photo_moments(start: float, end: float, count: int) -> list[float]:
    length = max(0.0, end - start)
    if count == 1:
        return [start + length / 2]
    if count == 2:
        return [start + length / 3, start + length * 2 / 3]
    return [start + min(0.3, length / 4), start + length / 2, max(start, end - min(0.3, length / 4))]


def _check_effects(index: int, parts: dict[str, Any]) -> None:
    zoom = parts.get("zoom")
    if zoom not in (None, *ZOOMS):
        raise EditToolError(f"{index}번째 항목: zoom은 'zoom'(확대)·'push'(천천히 줌)·null(빼기) 중 하나입니다.")
    for text in parts.get("texts") or []:
        if not isinstance(text, dict) or text.get("kind") not in TEXT_KINDS or not str(text.get("text") or "").strip():
            raise EditToolError(f"{index}번째 항목: 글자는 {{kind: 'react'|'narr', text, at(컷 안 초)}} 꼴입니다.")
    for sound in parts.get("sounds") or []:
        if not isinstance(sound, dict) or sound.get("name") not in SOUND_NAMES:
            raise EditToolError(f"{index}번째 항목: 효과음 name은 {'·'.join(SOUND_NAMES)} 중 하나입니다.")


def _loud_text(value: Loudness) -> str:
    if value.mean_db is None:
        return "없음"
    return f"평균 {value.mean_db:.0f}dB · 가장 큰 {value.max_db:.0f}dB"


def _cut_line(cut: dict[str, Any], score: int | None) -> str:
    effects = []
    if cut.get("zoom"):
        effects.append({"zoom": "확대", "push": "천천히 줌"}.get(cut["zoom"], str(cut["zoom"])))
    effects.extend(f"글자 '{text}'" for text in cut.get("texts") or [])
    effects.extend(f"효과음 {sound}" for sound in cut.get("sounds") or [])
    return (
        f"{cut['number']} | {_clock(cut.get('timeline_start', 0.0))} | {float(cut.get('length', 0.0)):.1f}초 | "
        f"{_short_name(cut['source_filename'])} {cut['start_seconds']:.1f}~{cut['end_seconds']:.1f}초 | "
        f"{_score_text(score)} | {_one_line(cut.get('speech'))} | {_one_line(cut.get('caption'), 60)} | "
        f"{', '.join(effects) or '-'}"
    )


def _pick_line(scene: dict[str, Any]) -> str:
    return (
        f"  장면{scene.get('number')} {scene.get('clock', '')} {scene.get('clip_start', 0):.1f}~"
        f"{scene.get('clip_end', 0):.1f}초 · {scene.get('score')}점 · {scene.get('what', '')} · {scene.get('why', '')}"
    )


def _score_text(score: int | None) -> str:
    return "-" if score is None else f"{score}점"


def _short_name(filename: str) -> str:
    # DJI_20261112072141_0788_D.MP4 -> 0788
    parts = filename.rsplit(".", 1)[0].split("_")
    return parts[2] if len(parts) >= 4 and parts[0] == "DJI" else filename


def _one_line(text: Any, limit: int = 120) -> str:
    value = " ".join(str(text or "").split()).replace("|", "/")
    return value if len(value) <= limit else value[: limit - 1] + "…"


def _clock(seconds: float) -> str:
    seconds = max(0.0, float(seconds))
    return f"{int(seconds // 60):02d}:{seconds % 60:04.1f}"
