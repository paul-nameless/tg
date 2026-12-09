import json
import os
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from tests.test_player import controller, voice
from tg.controllers import Controller
from tg.msg import MsgProxy
from tg.player import load_resume, load_voice_speed, save_state, save_voice_speed

SAVED = {"chat_id": 5, "msg_id": 3, "position": 12.5, "duration": 30, "title": "Bob"}


class StateFileTest(unittest.TestCase):
    def test_speed_and_resume_share_the_file(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "player.json")
            save_voice_speed(path, 1.3)
            save_state(path, resume=SAVED)
            save_voice_speed(path, 1.4)
            self.assertEqual(load_voice_speed(path, 1.0), 1.4)
            self.assertEqual(load_resume(path), SAVED)
            save_state(path, resume=None)
            self.assertIsNone(load_resume(path))

    def test_broken_resume_is_ignored(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "player.json")
            for resume in ([1], {"chat_id": "x", "msg_id": 3, "position": 1}):
                with open(path, "w") as f:
                    json.dump({"resume": resume}, f)
                self.assertIsNone(load_resume(path))


class ResumeTest(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.dir.name, "player.json")
        patcher = patch("tg.controllers.SPEED_FILE", self.path)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.dir.cleanup)

    def ctrl(self) -> tuple[Controller, MagicMock]:
        ctrl, m = controller([voice(3), voice(4)])
        ctrl.resume = dict(SAVED)
        ctrl.render_player = MagicMock()
        ctrl.render_msgs_of = MagicMock()
        return ctrl, m.player

    def test_saved_msg_starts_at_its_position(self) -> None:
        ctrl, player = self.ctrl()
        ctrl.play_msg(MsgProxy(voice(3)))
        self.assertEqual(player.play.call_args.args[5], 12.5)
        ctrl.play_msg(MsgProxy(voice(4)))
        self.assertEqual(player.play.call_args.args[5], 0.0)

    def test_near_the_end_starts_over(self) -> None:
        ctrl, player = self.ctrl()
        assert ctrl.resume
        ctrl.resume["position"] = 29.5
        ctrl.play_msg(MsgProxy(voice(3)))
        self.assertEqual(player.play.call_args.args[5], 0.0)

    def test_playing_is_remembered_on_change(self) -> None:
        ctrl, player = self.ctrl()
        player.playing, player.key = True, (5, 4)
        player.position.return_value = 7.04
        player.duration, player.title = 30, "Bob · voice"
        ctrl.model.playing = None
        ctrl.on_player_change()
        saved = load_resume(self.path)
        assert saved
        self.assertEqual((saved["msg_id"], saved["position"]), (4, 7.0))

    def test_finished_msg_is_forgotten(self) -> None:
        ctrl, _ = self.ctrl()
        ctrl.play_neighbour = MagicMock()
        ctrl.auto_next((5, 3))
        self.assertIsNone(ctrl.resume)
        self.assertIsNone(load_resume(self.path))

    def test_status_shows_the_saved_msg_when_idle(self) -> None:
        ctrl, player = self.ctrl()
        self.assertEqual(ctrl.resume_status(), "⏸ 0:12 / 0:30 · Bob")
        player.key = (5, 4)
        self.assertEqual(ctrl.resume_status(), "")

    def test_menu_resumes_or_forgets_when_idle(self) -> None:
        for key, played, kept in ((" ", True, True), ("s", False, False)):
            ctrl, _ = self.ctrl()
            ctrl.view = MagicMock()
            ctrl.view.get_key.return_value = key
            ctrl.queue = MagicMock()
            model = MagicMock()
            model.msgs.get_message.return_value = voice(3)
            ctrl.model = model
            ctrl.play_msg = MagicMock()
            ctrl.player_menu()
            self.assertEqual(ctrl.play_msg.called, played)
            self.assertEqual(ctrl.resume is not None, kept)


if __name__ == "__main__":
    unittest.main()
