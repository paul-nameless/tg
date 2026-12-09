import os
import signal
import tempfile
import unittest
from typing import Any
from unittest.mock import MagicMock, patch

from tg import config
from tg.controllers import (
    PALETTE_KEY,
    PLAYER_KEY,
    Controller,
    chat_handler,
    free_key,
    msg_handler,
)
from tg.msg import MsgProxy
from tg.player import Player, load_voice_speed, save_voice_speed
from tg.views import TIME, media_line


def done(path: str = "/tmp/v.oga") -> Any:
    return lambda: path


class PlayerTest(unittest.TestCase):
    def setUp(self) -> None:
        self.clock = [100.0]
        clock = patch("tg.player.time.monotonic", side_effect=lambda: self.clock[0])
        thread = patch("tg.player.threading.Thread")
        kill = patch("tg.player.os.kill")
        self.popen = MagicMock()
        self.popen.return_value.pid = 42
        self.popen.return_value.poll.return_value = None
        popen = patch("tg.player.subprocess.Popen", self.popen)
        for patcher in (clock, thread, popen):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.kill = kill.start()
        self.addCleanup(kill.stop)

    def cmd(self) -> list[str]:
        return self.popen.call_args.args[0]

    def test_play_pause_seek_speed(self) -> None:
        p = Player(on_change=MagicMock())
        p.play("Bob · voice", 60, (1, 2), 1.5, done())
        self.assertIn("atempo=1.5", self.cmd())
        self.clock[0] += 10
        self.assertEqual(p.position(), 15)
        p.toggle_pause()
        self.kill.assert_called_with(42, signal.SIGSTOP)
        self.clock[0] += 30
        self.assertTrue(p.status().startswith("⏸ 0:15 / 1:00"))
        p.seek(10)
        self.assertIn("25.00", self.cmd())
        self.assertIsNotNone(p.paused_at)
        p.toggle_pause()
        p.change_speed(-0.2)
        self.assertEqual(p.speed, 1.3)
        self.assertIn("atempo=1.3", self.cmd())
        p.stop()
        self.assertFalse(p.playing)

    def test_speed_limit_does_not_restart(self) -> None:
        p = Player(on_change=MagicMock())
        p.play("voice", 60, (1, 2), 3.0, done())
        calls = self.popen.call_count
        p.change_speed(0.1)
        self.assertEqual(self.popen.call_count, calls)

    def test_stream_url_seeks_fast_with_ss(self) -> None:
        url = "http://127.0.0.1:5/t/7"
        p = Player(on_change=MagicMock())
        p.play("voice", 60, (1, 2), 1.0, lambda: url)
        self.assertNotIn("-ss", self.cmd())
        self.assertEqual(self.cmd()[-2:], ["-i", url])
        self.assertIn("+fastseek", self.cmd())
        p.seek(8)
        self.assertIn("8.00", self.cmd())
        p.play("voice", 60, (1, 3), 1.0, done())
        self.assertNotIn("+fastseek", self.cmd())

    def test_ffplay_skips_http_proxy(self) -> None:
        with patch.dict(os.environ, {"http_proxy": "http://proxy:3128"}):
            Player(on_change=MagicMock()).play("v", 60, (1, 2), 1.0, done())
        self.assertNotIn("http_proxy", self.popen.call_args.kwargs["env"])

    def test_natural_end_and_early_exit(self) -> None:
        p = Player(on_change=MagicMock())
        on_end, on_error = MagicMock(), MagicMock()
        p.on_end, p.on_error = on_end, on_error
        p.play("voice", 30, (1, 2), 1.0, done())
        self.clock[0] += 29
        first = MagicMock()
        first.wait.return_value = 0
        p.proc = first
        p._wait(first)
        on_end.assert_called_once_with((1, 2))
        p.play("voice", 30, (1, 3), 1.0, done())
        second = MagicMock()
        second.wait.return_value = 0
        p.proc = second
        p._wait(second)
        on_error.assert_called_once_with("voice")
        self.assertEqual(on_end.call_count, 1)
        self.assertIsNone(p.key)

    def test_stalled_stream_is_an_error(self) -> None:
        p = Player(on_change=MagicMock())
        on_end, on_error = MagicMock(), MagicMock()
        p.on_end, p.on_error = on_end, on_error
        p.play("podcast", 3600, (1, 2), 1.0, done())
        self.clock[0] += 600
        p.stalled = True
        proc = MagicMock()
        proc.wait.return_value = 0
        p.proc = proc
        p._wait(proc)
        on_error.assert_called_once_with("podcast")
        on_end.assert_not_called()

    def test_short_voice_seek_stays_inside(self) -> None:
        p = Player(on_change=MagicMock())
        p.play("voice", 1, (1, 2), 1.0, done())
        p.seek(10)
        self.assertNotIn("-ss", self.cmd())

    def test_shorter_than_reported_still_counts_as_end(self) -> None:
        p = Player(on_change=MagicMock())
        on_end, on_error = MagicMock(), MagicMock()
        p.on_end, p.on_error = on_end, on_error
        p.play("song", 300, (1, 2), 1.0, done())
        self.clock[0] += 280
        proc = MagicMock()
        proc.wait.return_value = 0
        p.proc = proc
        p._wait(proc)
        on_end.assert_called_once_with((1, 2))
        on_error.assert_not_called()


def voice(
    msg_id: int,
    downloaded: bool = True,
    kind: str = "messageVoiceNote",
    prefix: int = 0,
) -> dict[str, Any]:
    file = {
        "id": msg_id * 10,
        "size": 10**6,
        "local": {
            "path": f"/tmp/{msg_id}.oga" if downloaded or prefix else "",
            "is_downloading_completed": downloaded,
            "downloaded_prefix_size": prefix,
        },
    }
    content: dict[str, Any] = {"@type": kind, "is_listened": True}
    if kind == "messageVoiceNote":
        content["voice_note"] = {
            "duration": 30,
            "voice": file,
            "mime_type": "audio/ogg",
        }
    else:
        content["text"] = {"text": "hi"}
    return {
        "@type": "message",
        "id": msg_id,
        "chat_id": 5,
        "date": 0,
        "sender_id": {"user_id": 1},
        "content": content,
    }


class Mocks:
    def __init__(self) -> None:
        self.player = MagicMock()
        self.player.key = None
        self.player.playing = False
        self.tg = MagicMock()
        self.download = MagicMock()
        self.info = MagicMock()
        self.error = MagicMock()
        self.stream = MagicMock()
        self.stream.url.return_value = "http://127.0.0.1:5/t/30"


def controller(msgs: list[dict[str, Any]]) -> tuple[Controller, Mocks]:
    m = Mocks()
    ctrl = Controller.__new__(Controller)
    ctrl.model = MagicMock()
    ctrl.model.msgs.msgs = {5: {msg["id"]: msg for msg in msgs}}
    ctrl.model.msgs.msg_ids = {5: [msg["id"] for msg in msgs]}
    ctrl.model.users.get_user_label.return_value = "Bob"
    ctrl.model.downloads = {}
    ctrl.tg = m.tg
    ctrl.player = m.player
    ctrl.stream = m.stream
    ctrl.playing_kind = None
    ctrl.voice_speed = 1.5
    ctrl.resume = None
    ctrl.download = m.download
    ctrl.present_info = m.info
    ctrl.present_error = m.error
    ctrl.ticker = MagicMock()
    return ctrl, m


class ControllerPlayerTest(unittest.TestCase):
    def test_play_downloaded_voice_marks_it_listened(self) -> None:
        ctrl, m = controller([voice(3)])
        ctrl.play_msg(MsgProxy(voice(3)))
        args = m.player.play.call_args.args
        self.assertEqual(args[:4], ("Bob · voice", 30, (5, 3), 1.5))
        self.assertEqual(args[4](), "/tmp/3.oga")
        m.tg.open_message_content.assert_called_once_with(5, 3)
        m.stream.url.assert_not_called()

    def test_not_downloaded_voice_streams_at_once(self) -> None:
        ctrl, m = controller([voice(3, downloaded=False)])
        ctrl.play_msg(MsgProxy(voice(3, downloaded=False)))
        source = m.player.play.call_args.args[4]
        self.assertEqual(source(), "http://127.0.0.1:5/t/30")
        m.stream.url.assert_called_once_with(30)
        self.assertEqual(ctrl.model.downloads, {30: (5, 3)})
        m.download.assert_not_called()
        ctrl.model.msgs.msgs[5][3] = voice(3)
        self.assertEqual(source(), "/tmp/3.oga")

    def test_msg_without_file_is_an_error(self) -> None:
        msg = voice(3, downloaded=False)
        msg["content"]["voice_note"]["voice"]["id"] = 0
        ctrl, m = controller([msg])
        ctrl.play_msg(MsgProxy(msg))
        m.error.assert_called_once()
        m.player.play.assert_not_called()

    def test_streaming_keeps_a_full_download_alive(self) -> None:
        ctrl, _ = controller([voice(3, downloaded=False), voice(4, downloaded=False)])
        ctrl.model.streamed = set()
        ctrl.model.downloads = {40: (5, 4)}
        ctrl.play_msg(MsgProxy(voice(3, downloaded=False)))
        ctrl.play_msg(MsgProxy(voice(4, downloaded=False)))
        self.assertEqual(ctrl.model.streamed, {30})
        self.assertEqual(ctrl.model.downloads, {40: (5, 4), 30: (5, 3)})

    def test_stream_stops_when_player_stops(self) -> None:
        ctrl, m = controller([])
        ctrl.render_player = MagicMock()
        ctrl.render_msgs_of = MagicMock()
        ctrl.model.playing = None
        m.player.playing = True
        ctrl.on_player_change()
        m.stream.stop.assert_not_called()
        m.player.playing = False
        ctrl.on_player_change()
        m.stream.stop.assert_called_once()

    def test_recording_pauses_the_player(self) -> None:
        ctrl, m = controller([])
        m.player.playing = True
        m.player.paused_at = None
        ctrl.view = MagicMock()
        ctrl.view.status.get_input.return_value = None
        with patch("tg.controllers.suspend"):
            ctrl.record_voice()
        self.assertEqual(m.player.toggle_pause.call_count, 2)

    def test_enter_on_playing_msg_pauses(self) -> None:
        ctrl, m = controller([voice(3)])
        m.player.key = (5, 3)
        m.player.playing = True
        ctrl.play_msg(MsgProxy(voice(3)))
        m.player.toggle_pause.assert_called_once()

    def test_next_skips_other_kinds_and_auto_next_is_guarded(self) -> None:
        ctrl, m = controller([voice(9), voice(8, kind="messageText"), voice(7)])
        m.player.key = (5, 7)
        ctrl.playing_kind = "voice"
        ctrl.auto_next((5, 6))
        m.player.play.assert_not_called()
        ctrl.auto_next((5, 7))
        self.assertEqual(m.player.play.call_args.args[2], (5, 9))
        m.player.key = (5, 9)
        ctrl.play_neighbour(1)
        m.info.assert_called_once_with("No next voice")


class SpeedAndKeysTest(unittest.TestCase):
    def test_voice_speed_is_remembered_and_clamped(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "player.json")
            self.assertEqual(load_voice_speed(path, 1.5), 1.5)
            save_voice_speed(path, 1.3)
            self.assertEqual(load_voice_speed(path, 1.0), 1.3)
            save_voice_speed(path, 0.1)
            self.assertEqual(load_voice_speed(path, 1.0), 0.5)

    def test_playing_message_shows_play_icon(self) -> None:
        msg = MsgProxy(voice(3))
        with patch.object(config, "MSG_KIND_GLYPHS", {}):
            playing = media_line(msg, "playing")
            paused = media_line(msg, "paused")
        self.assertEqual(playing[0][0], "🔊 ")
        self.assertEqual(paused[0][0], "🔈 ")
        self.assertTrue(all(style & TIME for _, style in playing))

    def test_player_key_bound_in_both_panes(self) -> None:
        assert PLAYER_KEY
        self.assertEqual(chat_handler[PLAYER_KEY].__name__, "player_menu")
        self.assertEqual(msg_handler[PLAYER_KEY].__name__, "player_menu")

    def test_palette_key_bound_in_both_panes(self) -> None:
        assert PALETTE_KEY
        self.assertEqual(chat_handler[PALETTE_KEY].__name__, "chat_commands")
        self.assertEqual(msg_handler[PALETTE_KEY].__name__, "msg_commands")
        self.assertEqual(msg_handler["^P"].__name__, "prev_msg")

    def test_taken_key_falls_back_to_free_default(self) -> None:
        with patch.object(config, "PLAYER_KEY", "p"):
            self.assertEqual(free_key("PLAYER_KEY", "w"), "w")
        with patch.object(config, "PLAYER_KEY", "w"):
            self.assertEqual(free_key("PLAYER_KEY", "."), "w")
        with patch.object(config, "PALETTE_KEY", "p"):
            self.assertIsNone(free_key("PALETTE_KEY", "j"))


if __name__ == "__main__":
    unittest.main()


class JumpTest(unittest.TestCase):
    def menu(self, key: str, duration: int = 100) -> tuple[MagicMock, MagicMock]:
        ctrl = Controller.__new__(Controller)
        player = MagicMock()
        player.playing = True
        player.duration = duration
        player.position.return_value = 30.0
        player.key = (5, 3)
        info = MagicMock()
        ctrl.player = player
        ctrl.present_info = info
        ctrl.model = MagicMock()
        ctrl.queue = MagicMock()
        ctrl.view = MagicMock()
        ctrl.view.get_key.return_value = key
        ctrl.render_player = MagicMock()
        ctrl.player_menu()
        return player, info

    def test_digit_jumps_to_its_tenth(self) -> None:
        player, _ = self.menu("7")
        player.seek.assert_called_once_with(40.0)

    def test_zero_jumps_to_start(self) -> None:
        player, _ = self.menu("0")
        player.seek.assert_called_once_with(-30.0)

    def test_unknown_length_does_not_jump(self) -> None:
        player, info = self.menu("5", duration=0)
        player.seek.assert_not_called()
        info.assert_called_once_with("Unknown length, can't jump")

    def test_zero_works_without_length(self) -> None:
        player, _ = self.menu("0", duration=0)
        player.seek.assert_called_once_with(-30.0)

    def test_jumps_past_the_downloaded_part(self) -> None:
        player, _ = self.menu("9")
        player.seek.assert_called_once_with(60.0)
