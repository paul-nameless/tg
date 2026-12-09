import json
import subprocess
import time
import unittest
from typing import Any
from unittest import mock

from tg import commands, controllers
from tg.controllers import Controller
from tg.models import Model


def msg(msg_id: int, text: str) -> dict[str, Any]:
    return {
        "id": msg_id,
        "chat_id": 7,
        "date": 1,
        "sender_id": {"user_id": 1},
        "content": {"@type": "messageText", "text": {"text": text}},
    }


def model_with(ids: list[int], current: int = 0) -> Model:
    model = Model(mock.Mock())
    model.users.get_me = mock.Mock(return_value={"id": 1})
    model.users.get_user_label = mock.Mock(return_value="Me")
    model.msgs.msg_ids[7] = ids
    for msg_id in ids:
        model.msgs.msgs[7][msg_id] = msg(msg_id, f"text {msg_id}")
    model.msgs.current_msgs[7] = current
    return model


CHAT = {"id": 7, "title": "Arya", "type": {"@type": "chatTypePrivate"}}


class PayloadTest(unittest.TestCase):
    def test_focused_selected_and_recent_msgs(self) -> None:
        model = model_with([30, 20, 10], current=1)
        data = commands.payload(model, CHAT)
        assert data is not None
        self.assertEqual(data["msg"]["id"], 20)
        self.assertEqual([m["id"] for m in data["selected"]], [20])
        self.assertEqual([m["id"] for m in data["msgs"]], [10, 20, 30])
        model.selected[7] = [30, 10]
        data = commands.payload(model, CHAT)
        assert data is not None
        self.assertEqual([m["id"] for m in data["selected"]], [10, 30])

    def test_env_for_shell_scripts(self) -> None:
        data = commands.payload(model_with([5]), CHAT)
        assert data is not None
        env = commands.env(data)
        self.assertEqual(
            (env["TG_CHAT_ID"], env["TG_CHAT_TITLE"], env["TG_MSG_ID"]),
            ("7", "Arya", "5"),
        )
        self.assertEqual(env["TG_MSG_TEXT"], "text 5")

    def test_empty_chat_has_no_payload(self) -> None:
        self.assertIsNone(commands.payload(model_with([]), CHAT))

    def test_actions(self) -> None:
        parse = commands.parse_action
        self.assertEqual(parse("plain words"), ("info", None, "plain words"))
        note = json.dumps({"type": "note", "msg_id": 5, "text": "hi"})
        self.assertEqual(parse(note), ("note", 5, "hi"))
        self.assertIsNone(parse(json.dumps({"type": "send", "text": "x"})))
        self.assertIsNone(parse("   "))


class RunTest(unittest.TestCase):
    def setUp(self) -> None:
        self.ctrl = Controller.__new__(Controller)
        self.ctrl.model = model_with([5])
        self.ctrl.model.chats.chats = [CHAT]
        self.ctrl.model.current_chat = 0
        self.hooks = mock.Mock()
        self.ctrl.hooks = self.hooks
        self.ctrl.view = mock.Mock()
        self.ctrl.queue = mock.Mock()
        self.shown: list[str] = []

        def show(level: str, text: str) -> None:
            self.shown.append(f"{level}: {text}" if level else text)

        self.ctrl.update_status = show  # ty: ignore[invalid-assignment]

    def run_bg(self, cmd: str) -> None:
        spec = {"name": "test", "cmd": cmd}
        with mock.patch("tg.controllers.Thread") as thread:
            self.ctrl.run_custom(spec)
        self.ctrl._run_custom(*thread.call_args.kwargs["args"])

    def test_stdin_gets_the_focused_msg(self) -> None:
        self.run_bg(
            'python3 -c \'import json,sys; print(json.load(sys.stdin)["msg"]["text"])\''
        )
        self.assertEqual(self.shown[-1], "text 5")

    def test_env_and_notes(self) -> None:
        note = '{"type": "note", "text": "seen $TG_MSG_ID"}'
        self.run_bg(
            f'cat >/dev/null; echo "{note.replace(chr(34), chr(92) + chr(34))}"'
        )
        self.hooks.add_notes.assert_called_once_with(7, [(5, "seen 5")])

    def test_failure_shows_stderr(self) -> None:
        self.run_bg("cat >/dev/null; echo boom >&2; exit 3")
        self.assertEqual(self.shown[-1], "Error: test failed: boom")

    def test_foreground_keeps_the_keyboard_and_gets_a_json_file(self) -> None:
        seen: list[str] = []

        def run(cmd: str, **kwargs: Any) -> Any:
            with open(kwargs["env"]["TG_JSON"]) as f:
                seen.append(f.read())
            self.assertNotIn("input", kwargs)
            return mock.Mock(returncode=0)

        with (
            mock.patch("tg.controllers.suspend"),
            mock.patch("tg.controllers.subprocess.run", side_effect=run),
        ):
            self.ctrl.run_custom({"name": "t", "cmd": "less", "background": False})
        self.assertIn('"text 5"', seen[0])

    def test_timeout_kills_the_whole_group(self) -> None:
        start = time.monotonic()
        with self.assertRaises(subprocess.TimeoutExpired):
            commands.run({"cmd": "sleep 30 & sleep 30", "timeout": 0.3}, "", {})
        self.assertLess(time.monotonic() - start, 5)

    def test_leftover_background_child_does_not_block(self) -> None:
        start = time.monotonic()
        code, out, _ = commands.run({"cmd": "sleep 3 & echo started"}, "", {})
        self.assertEqual((code, out), (0, "started\n"))
        self.assertLess(time.monotonic() - start, 2)

    def test_bad_bytes_are_replaced(self) -> None:
        _, out, _ = commands.run({"cmd": "printf 'a\\377b'"}, "", {})
        self.assertEqual(out, "a\ufffdb")


class RegisterTest(unittest.TestCase):
    def test_commands_join_the_palette_and_take_keys(self) -> None:
        with (
            mock.patch.dict(controllers.unbound_msg_commands),
            mock.patch.dict(controllers.msg_handler),
        ):
            controllers.register_commands(
                [
                    {"name": "zz test cmd", "cmd": "true", "key": "tz"},
                    {"name": "next pinned msg", "cmd": "true"},
                    {"cmd": "no name"},
                    {"name": "bad key", "cmd": "true", "key": ["t", "m"]},
                ]
            )
            self.assertIn("zz_test_cmd", controllers.unbound_msg_commands)
            self.assertEqual(controllers.msg_handler["tz"].__name__, "zz_test_cmd")
            self.assertNotIn("next_pinned_msg", controllers.unbound_msg_commands)
        controllers.views.MULTICHAR_KEYBINDINGS.remove("tz")


if __name__ == "__main__":
    unittest.main()
