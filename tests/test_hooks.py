import json
import sys
import threading
import time
import unittest
from collections import defaultdict
from typing import Any, cast
from unittest.mock import MagicMock, patch

from tg import config
from tg.hooks import Hooks, file_info, parse_line
from tg.msg import MsgProxy
from tg.views import MsgView

ME = 1
FRIEND = 2


def voice(msg_id: int, sender: int, downloaded: bool = True) -> dict[str, Any]:
    local = {"path": f"/tmp/{msg_id}.oga", "is_downloading_completed": downloaded}
    return {
        "@type": "message",
        "id": msg_id,
        "chat_id": 10,
        "date": 1700000000 + msg_id,
        "sender_id": {"user_id": sender},
        "content": {
            "@type": "messageVoiceNote",
            "is_listened": True,
            "caption": {"text": "", "entities": []},
            "voice_note": {
                "duration": 7,
                "voice": {"id": 100 + msg_id, "size": 1000, "local": local},
            },
        },
    }


def text(msg_id: int, sender: int, body: str) -> dict[str, Any]:
    return {
        "@type": "message",
        "id": msg_id,
        "chat_id": 10,
        "date": 1700000000 + msg_id,
        "sender_id": {"user_id": sender},
        "content": {"@type": "messageText", "text": {"text": body, "entities": []}},
    }


def fake_model(msgs: list[dict[str, Any]]) -> MagicMock:
    model = MagicMock()
    model.msgs.msgs = defaultdict(dict, {10: {m["id"]: m for m in msgs}})
    model.msgs.msg_ids = defaultdict(list, {10: sorted(model.msgs.msgs[10])[::-1]})
    model.downloads = {}
    model.streamed = set()
    model.get_me.return_value = {"id": ME}
    model.is_me.side_effect = lambda user_id: user_id == ME
    model.users.get_user_label.side_effect = lambda user_id: f"user{user_id}"
    return model


CHAT = {"id": 10, "title": "Bro", "type": {"@type": "chatTypePrivate"}}


def make_hooks(model: MagicMock, hooks: list[dict[str, Any]]) -> Hooks:
    with patch("tg.hooks.threading.Thread"), patch("tg.hooks.atexit.register"):
        return Hooks(model, MagicMock(), MagicMock(), hooks)


class ParseLineTest(unittest.TestCase):
    def test_note(self) -> None:
        line = json.dumps({"type": "note", "text": "- one\n- two"})
        self.assertEqual(parse_line(line), (None, "- one\n- two"))

    def test_note_for_msg(self) -> None:
        line = json.dumps({"type": "note", "msg_id": 5, "text": "hi"})
        self.assertEqual(parse_line(line), (5, "hi"))

    def test_strips_escape_sequences(self) -> None:
        line = json.dumps({"type": "note", "text": "\x1b[31mred\x1b[0m\x07"})
        self.assertEqual(parse_line(line), (None, "red"))

    def test_ignores_other_lines(self) -> None:
        for line in ("", "plain text", json.dumps({"type": "draft", "text": "x"})):
            self.assertIsNone(parse_line(line))


class FileInfoTest(unittest.TestCase):
    def sticker(self, thumbnail: dict[str, Any] | None) -> MsgProxy:
        content = {"@type": "messageSticker", "sticker": {"thumbnail": thumbnail}}
        return MsgProxy({"id": 1, "chat_id": 10, "content": content})

    def test_sticker_thumbnail(self) -> None:
        local = {"is_downloading_completed": True}
        photo = {"id": 7, "size": 300, "local": local}
        self.assertEqual(file_info(self.sticker({"photo": photo})), (7, True, 300))

    def test_sticker_without_thumbnail(self) -> None:
        self.assertEqual(file_info(self.sticker(None)), (None, False, None))


class RequestTest(unittest.TestCase):
    def test_payload_oldest_first_with_files(self) -> None:
        model = fake_model([voice(1, FRIEND), text(2, ME, "ok"), voice(3, FRIEND)])
        hooks = make_hooks(model, [{"cmd": "x", "types": ["voice"]}])
        hooks.request(CHAT)
        assert hooks.pending
        chat_id, raw, matched, downloads = hooks.pending
        payload = json.loads(raw)
        self.assertEqual((chat_id, matched, downloads), (10, [0], []))
        self.assertEqual(payload["me"], ME)
        self.assertEqual(payload["chat"]["title"], "Bro")
        msgs = payload["msgs"]
        self.assertEqual([m["id"] for m in msgs], [1, 2, 3])
        self.assertEqual(msgs[0]["file_path"], "/tmp/1.oga")
        self.assertEqual(msgs[0]["duration"], 7)
        self.assertEqual((msgs[1]["text"], msgs[1]["is_me"]), ("ok", True))

    def test_same_msgs_request_once(self) -> None:
        model = fake_model([voice(1, FRIEND)])
        hooks = make_hooks(model, [{"cmd": "x"}])
        hooks.request(CHAT)
        hooks.pending = None
        hooks.request(CHAT)
        self.assertIsNone(hooks.pending)

    def test_skips_chat_without_matching_types(self) -> None:
        model = fake_model([text(1, FRIEND, "hi")])
        hooks = make_hooks(model, [{"cmd": "x", "types": ["voice"]}])
        hooks.request(CHAT)
        self.assertIsNone(hooks.pending)

    def test_downloads_voice_after_debounce(self) -> None:
        model = fake_model([voice(1, FRIEND, downloaded=False)])
        hooks = make_hooks(model, [{"cmd": "true", "types": ["voice"]}])
        hooks.request(CHAT)
        download = cast(MagicMock, hooks.download)
        download.assert_not_called()
        assert hooks.pending
        self.assertEqual(hooks.pending[3], [(101, 10, 1)])
        hooks._process(hooks.pending)
        download.assert_called_once_with(101, 10, 1)

    def test_downloads_a_voice_that_was_only_streamed(self) -> None:
        model = fake_model([voice(1, FRIEND, downloaded=False)])
        model.downloads = {101: (10, 1)}
        for streamed, downloads in (({101}, [(101, 10, 1)]), (set(), [])):
            model.streamed = streamed
            hooks = make_hooks(model, [{"cmd": "true", "types": ["voice"]}])
            hooks.request(CHAT)
            assert hooks.pending
            self.assertEqual(hooks.pending[3], downloads)

    def test_switching_chat_forgets_dropped_job(self) -> None:
        model = fake_model([voice(1, FRIEND)])
        hooks = make_hooks(model, [{"cmd": "x"}])
        model.msgs.msgs[11] = model.msgs.msgs[10]
        model.msgs.msg_ids[11] = model.msgs.msg_ids[10]
        hooks.request(CHAT)
        hooks.request({**CHAT, "id": 11})
        self.assertNotIn(10, hooks.seen)


class DebounceTest(unittest.TestCase):
    def test_runs_only_chat_where_scrolling_stopped(self) -> None:
        model = fake_model([voice(1, FRIEND)])
        for chat_id in (11, 12):
            model.msgs.msgs[chat_id] = model.msgs.msgs[10]
            model.msgs.msg_ids[chat_id] = model.msgs.msg_ids[10]
        done = threading.Event()
        ran: list[int] = []

        def process(job: Any) -> None:
            ran.append(job[0])
            done.set()

        with patch("tg.hooks.DEBOUNCE", 0.2), patch("tg.hooks.atexit.register"):
            hooks = Hooks(model, MagicMock(), MagicMock(), [{"cmd": "x"}])
            hooks._process = process
            for chat_id in (10, 11, 12):
                hooks.request({**CHAT, "id": chat_id})
                time.sleep(0.1)
            self.assertTrue(done.wait(2))
        self.assertEqual(ran, [12])

    def test_moving_to_chat_without_job_drops_pending(self) -> None:
        model = fake_model([voice(1, FRIEND)])
        model.msgs.msgs[11] = {2: text(2, FRIEND, "hi")}
        model.msgs.msg_ids[11] = [2]
        hooks = make_hooks(model, [{"cmd": "x", "types": ["voice"]}])
        hooks.request(CHAT)
        hooks.request({**CHAT, "id": 11})
        self.assertIsNone(hooks.pending)
        self.assertNotIn(10, hooks.seen)


class CancelTest(unittest.TestCase):
    def test_switching_chat_kills_running_hook(self) -> None:
        model = fake_model([voice(1, FRIEND)])
        model.msgs.msgs[11] = model.msgs.msgs[10]
        model.msgs.msg_ids[11] = model.msgs.msg_ids[10]
        hooks = make_hooks(model, [{"cmd": "x"}])
        hooks.running, hooks.proc, hooks.seen[10] = 10, MagicMock(), ()
        with patch.object(Hooks, "_kill") as kill:
            hooks.request({**CHAT, "id": 11})
            hooks.request({**CHAT, "id": 11})
        kill.assert_called_once_with(hooks.proc)
        self.assertNotIn(10, hooks.seen)

    def test_killed_hook_keeps_streamed_notes(self) -> None:
        model = fake_model([voice(1, FRIEND)])
        model.msgs.msgs[11] = model.msgs.msgs[10]
        model.msgs.msg_ids[11] = model.msgs.msg_ids[10]
        script = (
            "import json, time; "
            'print(json.dumps({"type": "note", "msg_id": 1, "text": "new"}), '
            "flush=True); time.sleep(30)"
        )
        hooks = make_hooks(model, [{"cmd": f"{sys.executable} -c '{script}'"}])
        hooks.notes[10] = {0: [(1, "old"), (2, "kept")]}
        hooks.running = 10
        thread = threading.Thread(target=hooks._process, args=((10, "{}", [0], []),))
        thread.start()
        deadline = time.monotonic() + 5
        while hooks.note(10)[0] != (1, "new") and time.monotonic() < deadline:
            time.sleep(0.01)
        hooks.request({**CHAT, "id": 11})
        thread.join(5)
        self.assertFalse(thread.is_alive())
        self.assertEqual(hooks.note(10), [(1, "new"), (2, "kept")])
        self.assertIsNone(hooks.running)


class EvictTest(unittest.TestCase):
    def test_evicted_chat_runs_again(self) -> None:
        hooks = make_hooks(fake_model([]), [])
        hooks.seen = {10: (), 11: ()}
        with patch("tg.hooks.MAX_CHATS", 1):
            hooks._set(10, 0, [(1, "a")])
            hooks._set(11, 0, [(1, "b")])
        self.assertEqual(list(hooks.notes), [11])
        self.assertEqual(list(hooks.seen), [11])


class RunTest(unittest.TestCase):
    def run_script(self, script: str) -> Hooks:
        hooks = make_hooks(fake_model([]), [])
        hooks.hooks = [{"cmd": f"{sys.executable} -c '{script}'"}]
        hooks._run(10, 0, json.dumps({"chat": CHAT, "msgs": []}))
        return hooks

    def test_collects_notes(self) -> None:
        script = (
            'import json, sys; title = json.load(sys.stdin)["chat"]["title"]; '
            'print(json.dumps({"type": "note", "text": title})); '
            'print(json.dumps({"type": "note", "msg_id": 3, "text": "two"}))'
        )
        hooks = self.run_script(script)
        self.assertEqual(hooks.note(10), [(None, "Bro"), (3, "two")])
        cast(MagicMock, hooks.on_change).assert_called()

    def test_empty_output_clears_notes(self) -> None:
        hooks = self.run_script("pass")
        hooks.notes[10] = {0: [(None, "old")]}
        hooks._run(10, 0, "{}")
        self.assertEqual(hooks.note(10), [])

    def test_failure_keeps_previous_notes(self) -> None:
        hooks = self.run_script("import sys; sys.exit(1)")
        hooks.notes[10] = {0: [(None, "old")]}
        hooks._run(10, 0, "{}")
        self.assertEqual(hooks.note(10), [(None, "old")])


class NoteRowsTest(unittest.TestCase):
    def view(self) -> MsgView:
        view = MsgView.__new__(MsgView)
        view.h, view.w = 60, 40
        return view

    def test_wraps_under_bar(self) -> None:
        rows = self.view()._note_rows(["- " + "word " * 10])
        self.assertGreater(len(rows), 1)
        self.assertTrue(all(row[1][0] == "▎" for row in rows))

    def test_caps_rows(self) -> None:
        with patch.object(config, "HOOK_NOTE_MAX_LINES", 3):
            rows = self.view()._note_rows(["a\nb\nc\nd\ne"])
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[-1][-1][0], "… +3 lines, press N")


class MsgNoteTest(unittest.TestCase):
    def view(self) -> MsgView:
        view = MsgView.__new__(MsgView)
        view.h, view.w = 60, 40
        view.model = MagicMock()
        view.model.users.get_user_label.return_value = "Bro"
        view._get_flags = lambda msg_proxy: ""
        view.msg_notes = {1: ["• a\n• b\n• c"]}
        return view

    def texts(self, selected: bool) -> list[str]:
        rows, _ = self.view()._msg_rows(MsgProxy(voice(1, FRIEND)), selected)
        return ["".join(text for text, _ in row) for row in rows]

    def test_note_under_its_msg(self) -> None:
        texts = self.texts(False)
        self.assertEqual(len(texts), 4)
        self.assertEqual(texts[1].rstrip(), "   ▎ • a")

    def test_selected_msg_shows_full_note(self) -> None:
        with patch.object(config, "MSG_MAX_LINES", 2):
            self.assertEqual(len(self.texts(False)), 2)
            self.assertEqual(len(self.texts(True)), 4)


if __name__ == "__main__":
    unittest.main()
