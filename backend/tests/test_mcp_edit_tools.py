from unittest import IsolatedAsyncioTestCase, TestCase

import httpx
from mcp import Client

from backend.app.mcp.edit_server import create_edit_server
from backend.app.mcp.edit_tools import CutoryEditTools, EditToolError

PROJECT = "4b486812-7f08-4985-8b0a-4cb6dc85aae4"
SOURCE = "1642ca47-0395-4d40-bcc0-3887706dcbd2"
JPEG = b"\xff\xd8\xff\xe0fake-jpeg"

ROOM = {
    "cuts": [
        {"number": 1, "candidate_id": "c1", "source_video_id": SOURCE,
         "source_filename": "DJI_20261112072141_0788_D.MP4", "start_seconds": 13.97, "end_seconds": 16.47,
         "timeline_start": 0.0, "length": 2.5, "speech": "(대사 없음)", "caption": "손 흔드는 옆모습",
         "zoom": None, "texts": [], "sounds": []},
        {"number": 2, "candidate_id": "c2", "source_video_id": SOURCE,
         "source_filename": "DJI_20261112072141_0788_D.MP4", "start_seconds": 20.0, "end_seconds": 26.0,
         "timeline_start": 2.5, "length": 6.0, "speech": "[나] 오늘 | 학원 간다", "caption": "차 안",
         "zoom": "zoom", "texts": ["아우 진짜?!"], "sounds": ["띠용"]},
    ],
    "total_seconds": 8.5,
    "unused": [{"number": 1, "candidate_id": "c3", "source_video_id": SOURCE,
                "source_filename": "DJI_20261112072141_0788_D.MP4", "start_seconds": 0.2, "end_seconds": 3.3,
                "speech": "(대사 없음)"}],
    "undo_count": 3,
}
PICK = {
    "rules": ["한 컷은 5.5초 안팎"],
    "picked": {
        "title": "개발학원 하루", "summary": "차 안에서 저녁까지", "target_minutes": 8.0,
        "made_at": "2026-11-27", "model": "claude-sonnet-5-5",
        "chapters": [{"title": "출근길", "description": "차 안", "scenes": [
            {"number": 2, "candidate_id": "c1", "clock": "07:21", "clip_start": 13.97, "clip_end": 16.47,
             "score": 2, "what": "손 흔듦", "why": "출근룩"},
            {"number": 3, "candidate_id": "c2", "clock": "07:22", "clip_start": 20.0, "clip_end": 26.0,
             "score": 3, "what": "수다", "why": "내 목소리"}]}],
        "left_out": [{"number": 1, "candidate_id": "c3", "clock": "07:20", "clip_start": 0.2, "clip_end": 3.3,
                      "score": 0, "what": "흔들림", "why": "어두움"}],
    },
}


class FakeCutory:
    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        if request.method != "GET":
            return httpx.Response(405)
        if path == "/projects":
            return httpx.Response(200, json={"items": [
                {"project_id": PROJECT, "name": "학원 하루", "source_count": 35, "has_edit_plan": True}]})
        if path == f"/projects/{PROJECT}/chat-edit":
            return httpx.Response(200, json=ROOM)
        if path == f"/projects/{PROJECT}/scene-pick":
            return httpx.Response(200, json=PICK)
        if path == f"/projects/{PROJECT}/sources/{SOURCE}/thumb":
            return httpx.Response(200, content=JPEG, headers={"content-type": "image/jpeg"})
        return httpx.Response(404)


def _tools(fake: FakeCutory) -> CutoryEditTools:
    return CutoryEditTools(httpx.Client(base_url="http://cutory.test", transport=httpx.MockTransport(fake)))


class EditToolsTests(TestCase):
    def test_edit_plan_lists_cuts_with_score_and_effects(self) -> None:
        text = _tools(FakeCutory()).edit_plan(PROJECT)
        self.assertIn("컷 2개", text)
        self.assertIn("되돌리기 가능 3번", text)
        lines = text.splitlines()
        self.assertTrue(lines[2].startswith("1 | 00:00.0 | 2.5초 | 0788 14.0~16.5초 | 2점"))
        self.assertIn("확대, 글자 '아우 진짜?!', 효과음 띠용", lines[3])
        self.assertIn("[나] 오늘 / 학원 간다", lines[3])  # a "|" inside speech cannot break the columns

    def test_unused_and_pick_notes(self) -> None:
        tools = _tools(FakeCutory())
        self.assertIn("안씀1 | 0788 0.2~3.3초 | 3.1초 | 0점", tools.unused_scenes(PROJECT))
        notes = tools.scene_pick_notes(PROJECT)
        self.assertIn("[챕터 1] 출근길", notes)
        self.assertIn("[뺀 장면 1개]", notes)
        self.assertIn("내 규칙: 한 컷은 5.5초 안팎", notes)

    def test_only_reads(self) -> None:
        fake = FakeCutory()
        tools = _tools(fake)
        tools.list_projects()
        tools.edit_plan(PROJECT)
        tools.unused_scenes(PROJECT)
        tools.scene_pick_notes(PROJECT)
        tools.cut_photos(PROJECT, [1, 2], 3)
        self.assertEqual({request.method for request in fake.requests}, {"GET"})
        pick_calls = [r for r in fake.requests if r.url.path.endswith("/scene-pick")]
        self.assertTrue(all("run" not in str(r.url.params) for r in pick_calls))

    def test_photo_moments_and_limits(self) -> None:
        fake = FakeCutory()
        items = _tools(fake).cut_photos(PROJECT, [2], 2)
        self.assertEqual(len(items), 3)
        thumbs = [r for r in fake.requests if r.url.path.endswith("/thumb")]
        self.assertEqual([r.url.params["at"] for r in thumbs], ["22.0", "24.0"])
        with self.assertRaisesRegex(EditToolError, "없는 컷 번호"):
            _tools(FakeCutory()).cut_photos(PROJECT, [9])
        with self.assertRaisesRegex(EditToolError, "30개까지"):
            _tools(FakeCutory()).cut_photos(PROJECT, list(range(1, 32)))

    def test_server_down_message(self) -> None:
        def down(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("refused")
        tools = CutoryEditTools(httpx.Client(base_url="http://cutory.test", transport=httpx.MockTransport(down)))
        with self.assertRaisesRegex(EditToolError, "서버가 켜져 있는지"):
            tools.list_projects()


class EditServerProtocolTests(IsolatedAsyncioTestCase):
    async def test_tools_exposed_and_photos_are_images(self) -> None:
        server = create_edit_server(_tools(FakeCutory()))
        async with Client(server) as client:
            names = sorted(tool.name for tool in (await client.list_tools()).tools)
            self.assertEqual(names, ["cut_photos", "edit_plan", "list_projects", "scene_pick_notes", "unused_scenes"])
            result = await client.call_tool("cut_photos", {"project_id": PROJECT, "cut_numbers": [1], "per_cut": 1})
        self.assertFalse(result.is_error)
        kinds = [block.type for block in result.content]
        self.assertEqual(kinds, ["text", "image"])
        self.assertEqual(result.content[1].mime_type, "image/jpeg")

    async def test_tool_error_reaches_claude_as_error(self) -> None:
        server = create_edit_server(_tools(FakeCutory()))
        async with Client(server) as client:
            result = await client.call_tool("cut_photos", {"project_id": PROJECT, "cut_numbers": [99]})
        self.assertTrue(result.is_error)
        self.assertIn("없는 컷 번호", result.content[0].text)
