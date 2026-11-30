"""TODO 44-3: Claude Code saves a whole plan with some effects; one undo brings both back."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
from uuid import uuid4

from backend.app.services import cut_effects, longform_chat
from backend.app.services.longform_chat import ChatEditError, Cut


def _inputs(cuts, scenes, duration=30.0):
    source = uuid4()
    infos = {key: SimpleNamespace(source_video_id=source, found_end=10.0) for key in scenes}
    return longform_chat.ChatInputs(scenes=infos, cuts=tuple(cuts), durations={source: duration}, lines={})


class ToolEditTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.root = Path(self.folder.name)
        self.project = uuid4()
        self.a, self.b, self.c = uuid4(), uuid4(), uuid4()
        self.saved = []
        self.state = _inputs([Cut(self.a, 0.0, 4.0), Cut(self.b, 5.0, 9.0)], [self.a, self.b, self.c])

        def save(session, project_id, cuts):
            self.saved.append(list(cuts))
            self.state = _inputs(cuts, [self.a, self.b, self.c])
        self.patches = [mock.patch.object(longform_chat, "load_inputs", side_effect=lambda *a: self.state),
                        mock.patch.object(longform_chat, "_save_plan", side_effect=save)]
        for patch in self.patches:
            patch.start()

    def tearDown(self):
        for patch in self.patches:
            patch.stop()
        self.folder.cleanup()

    def test_saves_plan_and_only_given_effect_parts_then_one_undo_restores_both(self):
        before = cut_effects.set_sounds(cut_effects.set_zoom({}, self.b, "push"), self.b, [{"name": "쿵", "at": 1.0}])
        cut_effects.save_effects(self.root, self.project, before)
        count = longform_chat.tool_edit(
            None, self.root, self.project, [(self.b, 5.0, 8.0), (self.c, 28.0, 99.0)],
            {str(self.b): {"zoom": None, "texts": [{"kind": "react", "text": "헉", "at": 0.5}]},
             str(self.c): {"sounds": [{"name": "뿅", "at": 0.2}, {"name": "없는소리", "at": 1}]}},
            "  첫 컷 빼고   끝에 장면 추가 ")
        self.assertEqual(count, 2)
        self.assertEqual(self.saved[-1], [Cut(self.b, 5.0, 8.0), Cut(self.c, 28.0, 30.0)])  # end kept inside the video
        effects = cut_effects.load_effects(self.root, self.project)
        self.assertEqual(effects[str(self.b)], {"texts": [{"kind": "react", "text": "헉", "at": 0.5}],
                                                "sounds": [{"name": "쿵", "at": 1.0}]})  # sounds not given: kept
        self.assertEqual(effects[str(self.c)], {"sounds": [{"name": "뿅", "at": 0.2}]})
        chat = longform_chat.load_chat(self.root, self.project)
        self.assertEqual(chat["messages"][-1]["engine"], "claude-code")
        self.assertIn("첫 컷 빼고 끝에 장면 추가", chat["messages"][-1]["text"])
        self.assertEqual(chat["history"][-1]["label"], "첫 컷 빼고 끝에 장면 추가")

        longform_chat.undo(None, self.root, self.project)
        self.assertEqual(self.saved[-1], [Cut(self.a, 0.0, 4.0), Cut(self.b, 5.0, 9.0)])
        self.assertEqual(cut_effects.load_effects(self.root, self.project), before)

    def test_refuses_unknown_scene_short_cut_and_effect_outside_plan(self):
        stranger = uuid4()
        with self.assertRaisesRegex(ChatEditError, "없는 장면"):
            longform_chat.tool_edit(None, self.root, self.project, [(stranger, 0.0, 3.0)], None, "x")
        with self.assertRaisesRegex(ChatEditError, "짧아요"):
            longform_chat.tool_edit(None, self.root, self.project, [(self.a, 1.0, 1.5)], None, "x")
        with self.assertRaisesRegex(ChatEditError, "새 편집안에 없어요"):
            longform_chat.tool_edit(None, self.root, self.project, [(self.a, 0.0, 3.0)],
                                    {str(self.b): {"zoom": "zoom"}}, "x")
        self.assertEqual(self.saved, [])  # nothing was saved by a refused edit
        self.assertEqual(longform_chat.load_chat(self.root, self.project)["history"], [])


if __name__ == "__main__":
    unittest.main()
