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
            broken = (
                [1],
                {"chat_id": "x", "msg_id": 3, "position": 1},
                {"chat_id": 5, "msg_id": 3, "position": float("nan")},
                {"chat_id": 5, "msg_id": 3, "position": -1},
            )
            for resume in broken:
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
        save_state(self.path, resume=SAVED)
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
            play_saved = MagicMock()
            ctrl.play_saved = play_saved
            ctrl.player_menu()
            self.assertEqual(play_saved.called, played)
            self.assertEqual(ctrl.resume is not None, kept)


class SavedMsgTest(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = tempfile.TemporaryDirectory()
        patcher = patch(
            "tg.controllers.SPEED_FILE", os.path.join(self.dir.name, "player.json")
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.dir.cleanup)

    def go(
        self, chat_loaded: bool, found: bool
    ) -> tuple[Controller, MagicMock, MagicMock, MagicMock]:
        ctrl, m = controller([voice(3)])
        m.player.available.return_value = True
        ctrl.resume = dict(SAVED)
        ctrl.loading_saved = False
        ctrl.render = MagicMock()
        ctrl.render_player = MagicMock()
        error = MagicMock()
        ctrl.present_error = error
        model = MagicMock()
        model.set_current_chat_by_id.return_value = chat_loaded
        model.jump_to_msg.return_value = found
        model.msgs.msgs = {5: {3: voice(3)}}
        model.current_chat_id = 5
        ctrl.model = model
        play = MagicMock()
        ctrl.play_msg = play
        with patch("tg.controllers.Thread") as thread:
            thread.side_effect = lambda target, args, daemon: MagicMock(
                start=lambda: target(*args)
            )
            ctrl.play_saved()
        return ctrl, error, model, play

    def test_plays_the_loaded_msg(self) -> None:
        _, error, model, play = self.go(True, True)
        model.jump_to_msg.assert_called_once_with(5, 3)
        self.assertEqual(play.call_args.args[0].msg_id, 3)
        error.assert_not_called()

    def test_failed_load_keeps_it(self) -> None:
        ctrl, error, _, play = self.go(True, False)
        play.assert_not_called()
        self.assertIsNotNone(ctrl.resume)
        error.assert_called_once_with("Can't load the saved msg")

    def test_second_press_while_loading_is_ignored(self) -> None:
        ctrl, _ = controller([voice(3)])
        ctrl.resume = dict(SAVED)
        ctrl.loading_saved = True
        model = MagicMock()
        ctrl.model = model
        ctrl.go_to_saved(play=True)
        model.set_current_chat_by_id.assert_not_called()

    def test_unloaded_chat_keeps_it(self) -> None:
        ctrl, error, _, play = self.go(False, False)
        play.assert_not_called()
        self.assertIsNotNone(ctrl.resume)
        error.assert_called_once()


if __name__ == "__main__":
    unittest.main()
