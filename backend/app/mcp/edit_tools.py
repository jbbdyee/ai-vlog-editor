"""TODO 44: Cutory features as tools Claude Code can hold while it edits.

Every tool talks to the running Cutory server over HTTP (the same doors the app's
buttons use), so the server stays the only writer and nothing here opens the DB.
44-1 tools only read: no paid Claude call and no saved change can start from here.
"""
from __future__ import annotations

from dataclasses import dataclass
import os
from typing import Any

import httpx

DEFAULT_BASE_URL = "http://127.0.0.1:8000"
BASE_URL_ENV = "CUTORY_EDIT_TOOLS_BASE_URL"
MAX_PHOTO_CUTS = 30
MAX_PHOTOS_PER_CUT = 3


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
    def __init__(self, client: httpx.Client) -> None:
        self._client = client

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

    def cut_photos(self, project_id: str, cut_numbers: list[int], per_cut: int = 2) -> list[Photo | str]:
        if not cut_numbers:
            raise EditToolError("볼 컷 번호를 하나 이상 주세요.")
        if len(cut_numbers) > MAX_PHOTO_CUTS:
            raise EditToolError(f"한 번에 컷 {MAX_PHOTO_CUTS}개까지 볼 수 있습니다. 나눠서 불러 주세요.")
        per_cut = max(1, min(MAX_PHOTOS_PER_CUT, int(per_cut)))
        room = self._json(f"/projects/{project_id}/chat-edit")
        by_number = {cut["number"]: cut for cut in room.get("cuts", [])}
        missing = [number for number in cut_numbers if number not in by_number]
        if missing:
            raise EditToolError(f"없는 컷 번호: {missing}. 컷은 1~{len(by_number)}번입니다.")
        result: list[Photo | str] = []
        for number in cut_numbers:
            cut = by_number[number]
            result.append(_cut_line(cut, None))
            for at in _photo_moments(float(cut["start_seconds"]), float(cut["end_seconds"]), per_cut):
                response = self._get(
                    f"/projects/{project_id}/sources/{cut['source_video_id']}/thumb", at=round(at, 3)
                )
                result.append(Photo(label=f"{number}번 컷 · 원본 {at:.1f}초", data=response.content))
        return result

    # ---- helpers ----------------------------------------------------------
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
