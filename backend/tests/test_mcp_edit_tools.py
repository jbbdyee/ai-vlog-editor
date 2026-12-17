import json
from pathlib import Path
import tempfile
from unittest import IsolatedAsyncioTestCase, TestCase

import httpx
from mcp import Client

from backend.app.mcp.edit_server import create_edit_server
from backend.app.mcp.edit_clips import ClipError, Loudness, sound_notes
from backend.app.mcp.edit_tools import CutoryEditTools, EditToolError, Photo

PROJECT = "4b486812-7f08-4985-8b0a-4cb6dc85aae4"
SOURCE = "1642ca47-0395-4d40-bcc0-3887706dcbd2"
NO_PREVIEW = "f46694d0-7be5-41a5-9825-daec86c968ae"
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
    def __init__(self, refuse: str | None = None) -> None:
        self.requests: list[httpx.Request] = []
        self.posted: list[tuple[str, dict]] = []
        self._refuse = refuse

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        if request.method == "POST" and path in (f"/projects/{PROJECT}/chat-edit/tool-edit",
                                                 f"/projects/{PROJECT}/chat-edit/undo"):
            self.posted.append((path.rsplit("/", 1)[1], json.loads(request.content or b"{}")))
            if self._refuse:
                return httpx.Response(422, json={"detail": {"code": "X", "message": self._refuse}})
            return httpx.Response(200, json=dict(ROOM, undo_count=4))
        if request.method != "GET":
            return httpx.Response(405)
        if path == "/projects":
            return httpx.Response(200, json={"items": [
                {"project_id": PROJECT, "name": "학원 하루", "source_count": 35, "has_edit_plan": True}]})
        if path == f"/projects/{PROJECT}/chat-edit":
            return httpx.Response(200, json=ROOM)
        if path == f"/projects/{PROJECT}/scene-pick":
            return httpx.Response(200, json=PICK)
        if path in (f"/projects/{PROJECT}/sources/{SOURCE}/preview", f"/projects/{PROJECT}/sources/{NO_PREVIEW}/media"):
            return httpx.Response(200, content=b"video")
        if path == f"/projects/{PROJECT}/sources/{SOURCE}/face":
            start = float(request.url.params["start"])
            return httpx.Response(200, json={"summary": f"좋음 {start:.1f}~{start + 1:.1f}초", "looks": [], "trained_at": "t"})
        if path == f"/projects/{PROJECT}/sources/{SOURCE}/thumb":
            return httpx.Response(200, content=JPEG, headers={"content-type": "image/jpeg"})
        return httpx.Response(404)


class FakeClips:
    """Stands in for ffmpeg: records what would be cut and writes tiny files."""

    def __init__(self, loud: list[Loudness] | None = None, fail: bool = False) -> None:
        self.cuts: list[tuple[str, float, float]] = []
        self.joined: list[str] = []
        self.photos: list[tuple[str, float]] = []
        self._loud = list(loud or [])
        self._fail = fail

    def cut(self, url: str, start: float, length: float, target: Path) -> None:
        if self._fail:
            raise ClipError("ffmpeg가 실패했습니다.")
        self.cuts.append((url, round(start, 2), round(length, 2)))
        target.write_bytes(b"part")

    def join(self, parts: list[Path], target: Path) -> None:
        self.joined = [part.name for part in parts]
        target.write_bytes(b"clip")

    def loudness(self, clip: Path) -> Loudness:
        return self._loud.pop(0) if self._loud else Loudness(-25.0, -6.0)

    def photo(self, clip: Path, at: float) -> bytes:
        self.photos.append((clip.name, round(at, 2)))
        return JPEG


def _tools(fake: FakeCutory, clips: FakeClips | None = None, work_dir: Path | None = None) -> CutoryEditTools:
    return CutoryEditTools(httpx.Client(base_url="http://cutory.test", transport=httpx.MockTransport(fake)),
                           clips=clips or FakeClips(), work_dir=work_dir)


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

    def test_face_check_lists_cuts_and_unused(self) -> None:
        fake = FakeCutory()
        text = _tools(fake).face_check(PROJECT, [2], [1])
        lines = text.splitlines()
        self.assertEqual(lines[1], "2 | 0788 20.0~26.0초 | 좋음 20.0~21.0초")
        self.assertEqual(lines[2], "안씀1 | 0788 0.2~3.3초 | 좋음 0.2~1.2초")
        faces = [r for r in fake.requests if r.url.path.endswith("/face")]
        self.assertEqual([(r.url.params["start"], r.url.params["end"]) for r in faces], [("20.0", "26.0"), ("0.2", "3.3")])
        with self.assertRaisesRegex(EditToolError, "없는 번호: 9, 안씀5"):
            _tools(FakeCutory()).face_check(PROJECT, [9], [5])
        with self.assertRaisesRegex(EditToolError, "하나 이상"):
            _tools(FakeCutory()).face_check(PROJECT, [])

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


class CutClipTests(TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.work = Path(self._temp.name)

    def tearDown(self) -> None:
        self._temp.cleanup()

    def test_joins_cuts_in_order_from_previews_and_reports_sound(self) -> None:
        fake, clips = FakeCutory(), FakeClips([Loudness(-45.0, -20.0), Loudness(-25.0, -0.5)])
        result = _tools(fake, clips, self.work).cut_clip(PROJECT, [2, 1], photos_per_cut=1)
        preview = f"http://cutory.test/projects/{PROJECT}/sources/{SOURCE}/preview"
        self.assertEqual(clips.cuts, [(preview, 20.0, 6.0), (preview, 13.97, 2.5)])  # in the asked order
        self.assertEqual(clips.joined, ["cut01_2.mp4", "cut02_1.mp4"])
        text = result[0]
        self.assertIn("컷 2개 · 00:08.5", text)
        self.assertIn("편집안은 바뀌지 않았습니다", text)
        self.assertIn("확인 영상 00:00.0~00:06.0 · 소리 평균 -45dB · 가장 큰 -20dB · 아주 조용함", text)
        self.assertIn("찢어질 만큼 큼, 앞 컷보다 20dB 큼", text)
        self.assertEqual([item.label for item in result[1:]], ["2번 컷 · 확인 영상 00:03.0", "1번 컷 · 확인 영상 00:07.2"])
        self.assertTrue(all(isinstance(item, Photo) for item in result[1:]))
        files = sorted(path.name for path in self.work.rglob("*") if path.is_file())
        self.assertEqual(files, ["check.mp4", "cut01_2.mp4", "cut02_1.mp4"])  # everything stays in the temp folder
        self.assertTrue(all(request.method == "GET" for request in fake.requests))

    def test_falls_back_to_original_when_no_preview(self) -> None:
        fake, clips = FakeCutory(), FakeClips()
        cut = dict(ROOM["cuts"][0], source_video_id=NO_PREVIEW)
        fake_room = dict(ROOM, cuts=[cut])
        original = FakeCutory.__call__

        def call(self, request):
            if request.url.path == f"/projects/{PROJECT}/chat-edit":
                self.requests.append(request)
                return httpx.Response(200, json=fake_room)
            return original(self, request)
        fake.__class__ = type("NoPreviewCutory", (FakeCutory,), {"__call__": call})
        text = _tools(fake, clips, self.work).cut_clip(PROJECT, [1], photos_per_cut=0)[0]
        self.assertEqual(clips.cuts[0][0], f"http://cutory.test/projects/{PROJECT}/sources/{NO_PREVIEW}/media")
        self.assertIn("원본에서 잘라 온 파일 1개", text)

    def test_limits_and_ffmpeg_failure(self) -> None:
        tools = _tools(FakeCutory(), FakeClips(fail=True), self.work)
        with self.assertRaisesRegex(EditToolError, "20개까지"):
            tools.cut_clip(PROJECT, list(range(1, 22)))
        with self.assertRaisesRegex(EditToolError, "없는 컷 번호"):
            tools.cut_clip(PROJECT, [5])
        with self.assertRaisesRegex(EditToolError, "확인 영상을 만들지 못했습니다"):
            tools.cut_clip(PROJECT, [1])

    def test_sound_notes(self) -> None:
        notes = sound_notes([Loudness(None, None), Loudness(-30.0, -10.0), Loudness(-18.0, -3.0)])
        self.assertEqual(notes, [["소리 없음"], [], ["앞 컷보다 12dB 큼"]])


class SaveEditTests(TestCase):
    def test_numbers_become_scenes_and_only_given_effects_are_sent(self) -> None:
        fake = FakeCutory()
        text = _tools(fake).save_edit(PROJECT, [
            {"cut": 2, "start": 21.0, "zoom": None, "sounds": [{"name": "쿵", "at": 0.5}]},
            {"unused": 1},
            {"cut": 1, "texts": [{"kind": "narr", "text": "출근 중", "at": 0.3}]},
        ], "2번 컷 앞을 자르고 안 쓴 장면 추가")
        self.assertEqual(len(fake.posted), 1)
        door, body = fake.posted[0]
        self.assertEqual(door, "tool-edit")
        self.assertEqual(body["clips"], [
            {"candidate_id": "c2", "start_seconds": 21.0, "end_seconds": 26.0},
            {"candidate_id": "c3", "start_seconds": 0.2, "end_seconds": 3.3},
            {"candidate_id": "c1", "start_seconds": 13.97, "end_seconds": 16.47}])
        self.assertEqual(body["effects"], {"c2": {"zoom": None, "sounds": [{"name": "쿵", "at": 0.5}]},
                                           "c1": {"texts": [{"kind": "narr", "text": "출근 중", "at": 0.3}]}})
        self.assertEqual(body["label"], "2번 컷 앞을 자르고 안 쓴 장면 추가")
        self.assertIn("저장했습니다", text)
        self.assertIn("효과 바꾼 컷 2개", text)

    def test_bad_items_are_refused_before_anything_is_sent(self) -> None:
        fake = FakeCutory()
        tools = _tools(fake)
        cases = [
            ([{"cut": 9}], "reason", "9번 컷이 없습니다"),
            ([{"cut": 1, "unused": 1}], "reason", "하나만"),
            ([{"cut": 1, "start": 20, "end": 10}], "reason", "커야 합니다"),
            ([{"cut": 1, "zoom": "big"}], "reason", "zoom은"),
            ([{"cut": 1, "sounds": [{"name": "빵", "at": 0}]}], "reason", "효과음 name은"),
            ([{"cut": 1, "texts": [{"kind": "title", "text": "x"}]}], "reason", "글자는"),
            ([{"cut": 1}], " ", "reason에"),
            ([], "reason", "하나 이상"),
        ]
        for cuts, reason, message in cases:
            with self.subTest(message=message):
                with self.assertRaisesRegex(EditToolError, message):
                    tools.save_edit(PROJECT, cuts, reason)
        self.assertEqual(fake.posted, [])

    def test_server_refusal_and_undo(self) -> None:
        with self.assertRaisesRegex(EditToolError, "저장하지 못했습니다 \\(422\\): 없는 장면"):
            _tools(FakeCutory(refuse="없는 장면: c9")).save_edit(PROJECT, [{"cut": 1}], "x")
        fake = FakeCutory()
        self.assertIn("더 되돌리기 가능 4번", _tools(fake).undo_edit(PROJECT))
        self.assertEqual(fake.posted, [("undo", {})])


class EditServerProtocolTests(IsolatedAsyncioTestCase):
    async def test_tools_exposed_and_photos_are_images(self) -> None:
        server = create_edit_server(_tools(FakeCutory()))
        async with Client(server) as client:
            names = sorted(tool.name for tool in (await client.list_tools()).tools)
            self.assertEqual(names, ["cut_clip", "cut_photos", "edit_plan", "face_check", "list_projects", "save_edit",
                                     "scene_pick_notes", "undo_edit", "unused_scenes"])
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
