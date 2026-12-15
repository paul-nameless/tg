import curses
import unittest
from threading import RLock
from typing import Any
from unittest import mock
from unittest.mock import patch

from tests.helpers import make_controller, text_msg
from tg import controllers, utils, views
from tg.input import Editor, emojis, scroll_line
from tg.tdlib import ChatAction
from tg.views import StatusView


def ed(text: str, pos: int | None = None) -> Editor:
    editor = Editor()
    editor.insert(text)
    if pos is not None:
        editor.pos = pos
    return editor


class EditorTest(unittest.TestCase):
    def test_moves_and_deletes_within_bounds(self) -> None:
        e = ed("abc", 0)
        e.left()
        e.backspace()
        self.assertEqual((e.text, e.pos), ("abc", 0))
        e.end()
        e.right()
        e.delete()
        self.assertEqual((e.text, e.pos), ("abc", 3))
        e.backspace()
        self.assertEqual((e.text, e.pos), ("ab", 2))

    def test_emoji_is_one_step(self) -> None:
        thumbs = "\U0001f44d\U0001f3fd"
        family = "\U0001f468‍\U0001f469‍\U0001f467"
        e = ed(f"a{thumbs}{family}")
        e.backspace()
        self.assertEqual(e.text, f"a{thumbs}")
        e.left()
        self.assertEqual(e.pos, 1)
        e.delete()
        self.assertEqual(e.text, "a")

    def test_words(self) -> None:
        e = ed("hello big world")
        e.word_left()
        self.assertEqual(e.pos, 10)
        e.word_left()
        e.word_right()
        self.assertEqual(e.pos, 9)
        e.kill_word()
        self.assertEqual((e.text, e.pos), ("hello  world", 6))
        e.kill_word_forward()
        self.assertEqual(e.text, "hello ")

    def test_kill_to_start_and_end(self) -> None:
        e = ed("one two", 4)
        e.kill_start()
        self.assertEqual((e.text, e.pos), ("two", 0))
        e = ed("one two", 3)
        e.kill_end()
        self.assertEqual((e.text, e.pos), ("one", 3))

    def test_newlines_and_tabs_become_spaces(self) -> None:
        self.assertEqual(ed("a\r\nb\nc\rd\te").text, "a b c d e")
        self.assertEqual(ed("a\x00b\x1bc\u2028d").text, "abc d")
        self.assertEqual(ed("a\u00a0b\U0001fae9").text, "a\u00a0b\U0001fae9")

    def test_multiline_history_is_one_line(self) -> None:
        e = Editor(["one\ntwo", " \n"])
        e.up()
        self.assertEqual(e.text, "one two")
        e.up()
        self.assertEqual(e.text, "one two")

    def test_history_keeps_typed_text(self) -> None:
        e = Editor(["first", "", "second"])
        e.insert("typed")
        e.down()
        self.assertEqual(e.text, "typed")
        e.up()
        self.assertEqual(e.text, "second")
        e.up()
        e.up()
        self.assertEqual(e.text, "first")
        e.down()
        e.down()
        self.assertEqual((e.text, e.pos), ("typed", 5))

    def test_scroll_line_keeps_cursor_visible(self) -> None:
        self.assertEqual(scroll_line(ed("abcdefgh"), "> ", 7), ("> efgh", 6))
        self.assertEqual(scroll_line(ed("abc", 1), "", 10), ("abc", 1))

    def test_scroll_line_with_cursor_inside_cluster(self) -> None:
        e = ed("\U0001f44d", 0)
        e.insert("\U0001f468\u200d")
        self.assertEqual(scroll_line(e, "", 40)[0], e.text)

    def test_scroll_line_counts_wide_chars(self) -> None:
        utils.EMOJI_CLUSTERS = True
        try:
            thumbs = "\U0001f44d"
            self.assertEqual(scroll_line(ed(thumbs * 5), "", 7), (thumbs * 3, 6))
            self.assertEqual(scroll_line(ed(thumbs * 5, 0), "", 7), (thumbs * 3, 0))
        finally:
            utils.EMOJI_CLUSTERS = False


class FakeWin:
    def __init__(self, keys: list[Any]) -> None:
        self.keys = list(keys)
        self.delay = True

    def get_wch(self, *_: int) -> str | int:
        while self.keys and self.keys[0] is None:
            self.keys.pop(0)
            if not self.delay:
                raise curses.error
        if not self.keys:
            raise curses.error
        return self.keys.pop(0)

    def nodelay(self, flag: bool) -> None:
        self.delay = not flag

    def timeout(self, ms: int) -> None:
        self.delay = ms < 0

    def addstr(self, *_: Any) -> None:
        pass

    def erase(self) -> None:
        pass

    def move(self, *_: int) -> None:
        pass

    def refresh(self) -> None:
        pass

    def clear(self) -> None:
        pass


class PromptTest(unittest.TestCase):
    def run_keys(self, keys: list[Any], **kwargs: Any) -> str | None:
        status = StatusView.__new__(StatusView)
        status.w = 40
        win = FakeWin(keys)
        status.win = win  # ty: ignore[invalid-assignment]
        with (
            patch.object(curses, "curs_set"),
            patch.object(curses, "cbreak"),
            patch.object(curses, "noecho"),
            patch.object(curses, "keyname", return_value=b""),
            patch.object(
                curses, "unget_wch", side_effect=lambda c: win.keys.insert(0, c)
            ),
            patch.object(
                curses, "ungetch", side_effect=lambda c: win.keys.insert(0, c)
            ),
            patch.object(utils, "mouse"),
            patch.object(views, "paste_mode") as paste,
        ):
            result = status.get_input(**kwargs)
        self.assertEqual(paste.call_args_list[-1].args, (False,))
        return result

    def test_typing_and_enter(self) -> None:
        self.assertEqual(self.run_keys([*"hi", "\n"]), "hi")

    def test_bare_escape_cancels(self) -> None:
        self.assertIsNone(self.run_keys([*"hi", "\x1b", None]))

    def test_paste_with_newlines_is_not_sent(self) -> None:
        keys = ["a", "\x1b", *"[200~", *"one\rtwo", "\x1b", *"[201~", "\n"]
        self.assertEqual(self.run_keys(keys), "aone two")
        keys = ["\x1b", *"[200~", *"/tmp/f\n", "\x1b", *"[201~", "\n"]
        self.assertEqual(self.run_keys(keys), "/tmp/f")

    def test_alt_keys(self) -> None:
        keys = [*"one two", "\x1b", "b", "\x1b", "\x7f", "\n"]
        self.assertEqual(self.run_keys(keys), "two")
        self.assertEqual(self.run_keys([*"one two", "\x01", "\x1b", "d", "\n"]), " two")
        keys = [*"one two", "\x1b", curses.KEY_BACKSPACE, "\n"]
        self.assertEqual(self.run_keys(keys), "one ")
        keys = [*"one two", "\x1b", curses.KEY_LEFT, "\x1b", "d", "\n"]
        self.assertEqual(self.run_keys(keys), "one ")
        self.assertEqual(self.run_keys(["a", "\x1b", curses.KEY_UP, "\n"]), "a")

    def test_typed_zwj_is_kept(self) -> None:
        family = "\U0001f468\u200d\U0001f469"
        self.assertEqual(self.run_keys([*family, "\n"]), family)

    def test_ctrl_keys(self) -> None:
        self.assertEqual(self.run_keys([*"one two", "\x17", "\n"]), "one ")
        self.assertEqual(self.run_keys([*"one two", "\x15", "\n"]), "")
        self.assertEqual(self.run_keys([*"one", "\x01", "\x0b", "\n"]), "")
        self.assertEqual(self.run_keys([*"ab", "\x02", "\x04", "\n"]), "a")

    def test_up_recalls_history(self) -> None:
        editor = Editor(["old"])
        self.assertEqual(self.run_keys([curses.KEY_UP, "\n"], editor=editor), "old")
        editor = Editor(["old"])
        self.assertEqual(self.run_keys(["\x1b", *"[A", "\n"], editor=editor), "old")

    def test_colon_after_space_picks_emoji(self) -> None:
        def pick() -> str:
            return "\U0001f44d"

        self.assertEqual(
            self.run_keys([*"ok :", "\n"], pick_emoji=pick), "ok \U0001f44d"
        )
        self.assertEqual(self.run_keys([":", "\n"], pick_emoji=lambda: ""), ":")
        self.assertEqual(self.run_keys([*"a:", "\n"], pick_emoji=pick), "a:")
        self.assertEqual(self.run_keys([":", "\n"], pick_emoji=lambda: ":)"), ":)")

    def test_at_after_space_picks_member(self) -> None:
        def pick() -> str:
            return "@bob "

        self.assertEqual(self.run_keys([*"hi @", "\n"], pick_member=pick), "hi @bob ")
        self.assertEqual(self.run_keys([*"a@", "\n"], pick_member=pick), "a@")
        self.assertEqual(self.run_keys(["@", "\n"]), "@")


def typed(text: str, user_id: int) -> dict[str, Any]:
    return text_msg(text, sender_id={"user_id": user_id})


class TypeMsgTest(unittest.TestCase):
    def setUp(self) -> None:
        self.model = mock.Mock()
        self.model.msgs.lock = RLock()
        self.model.msgs.msgs = {
            7: {2: typed("later", 1), 1: typed("mine", 1), 3: typed("x", 5)}
        }
        self.model.is_me.side_effect = lambda user_id: user_id == 1
        self.model.chats.chats = [{"type": {"@type": "chatTypePrivate"}}]
        self.model.current_chat = 0
        self.tg = mock.Mock()
        self.view = mock.Mock()
        self.ctrl = make_controller(model=self.model, tg=self.tg, view=self.view)
        self.history: list[str] = []

    def type_msg(self, result: str | None) -> str | None:
        def get_input(
            prefix: str, editor: Editor, pick: Any, pick_member: Any
        ) -> str | None:
            self.history = editor.history
            self.pick_member = pick_member
            return result

        self.view.status.get_input.side_effect = get_input
        return self.ctrl.type_msg(7)

    def actions(self) -> list[ChatAction]:
        return [c.args[1] for c in self.tg.send_chat_action.call_args_list]

    def test_sends_stripped_text_with_my_history(self) -> None:
        self.assertEqual(self.type_msg(" hi "), "hi")
        self.assertEqual(self.history, ["mine", "later"])
        self.assertEqual(self.actions(), [ChatAction.chatActionTyping])

    def test_cancel_stops_typing(self) -> None:
        self.assertIsNone(self.type_msg(None))
        self.assertEqual(
            self.actions(), [ChatAction.chatActionTyping, ChatAction.chatActionCancel]
        )

    def pick(self, output: str) -> str:
        def call(cmd: str) -> None:
            with open(cmd.rsplit("> ", 1)[1], "w") as out:
                out.write(output)

        fake = mock.MagicMock()
        fake.return_value.__enter__.return_value.call.side_effect = call
        with patch.object(controllers, "suspend", fake):
            return self.ctrl.pick_emoji()

    def pick_member(self, output: str) -> str:
        def call(cmd: str) -> None:
            with open(cmd.rsplit("> ", 1)[1], "w") as out:
                out.write(output)

        fake = mock.MagicMock()
        fake.return_value.__enter__.return_value.call.side_effect = call
        with patch.object(controllers, "suspend", fake):
            return self.ctrl.pick_member()

    def test_pick_member(self) -> None:
        self.model.group_members.return_value = [5, 6]
        self.model.users.get_user.side_effect = lambda user_id: {
            5: {"first_name": "Bob", "usernames": {"active_usernames": ["bob"]}},
            6: {"first_name": "Ann", "last_name": "Lee"},
        }[user_id]
        self.assertEqual(self.pick_member("5\tBob\t@bob\n"), "@bob ")
        self.assertEqual(self.ctrl.mentions, {})
        self.assertEqual(self.pick_member("6\tAnn Lee\t\n"), "Ann Lee ")
        self.assertEqual(self.ctrl.mentions, {"Ann Lee": 6})
        self.assertEqual(self.pick_member("an\n"), "@an")
        self.assertEqual(self.pick_member(""), "")

    def test_pick_member_without_members(self) -> None:
        self.model.group_members.return_value = []
        with patch.object(self.ctrl, "present_info") as info:
            self.assertEqual(self.pick_member("5\tBob\t@bob\n"), "")
        info.assert_called_once_with("Can't list the members of this chat")

    def test_member_picker_only_in_groups(self) -> None:
        self.type_msg("hi")
        self.assertIsNone(self.pick_member)
        self.model.chats.chats = [{"type": {"@type": "chatTypeBasicGroup"}}]
        self.type_msg("hi")
        self.assertEqual(self.pick_member, self.ctrl.pick_member)

    def test_pick_emoji(self) -> None:
        self.assertEqual(self.pick("\U0001f44d\tthumbs up sign\n"), "\U0001f44d")
        self.assertEqual(self.pick(")\n"), ":)")
        self.assertEqual(self.pick(""), "")


class EmojisTest(unittest.TestCase):
    def test_faces_first_and_text_emojis_get_emoji_style(self) -> None:
        found = emojis()
        self.assertEqual(found[0], "\U0001f600")
        self.assertIn("\u2764\ufe0f", found)
        self.assertIn("\U0001f44d", found)
        self.assertEqual(len(found), len(set(found)))


if __name__ == "__main__":
    unittest.main()
