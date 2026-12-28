import io
import os
import tempfile
import unittest
from typing import Any
from unittest.mock import MagicMock, patch

from tests.helpers import make_controller
from tg import avatar, config, controllers
from tg.models import Model
from tg.update_handlers import update_chat_photo

ICAT = "icat --place {cols}x{rows}@0x0 {file_path}"
INFO = "\n".join(f"line {i}" for i in range(1, 31))


def photo(file_id: int = 3, path: str = "", done: bool = False) -> dict[str, Any]:
    local = {"path": path, "is_downloading_completed": done}
    return {
        "small": {"id": file_id - 1, "local": {"path": ""}},
        "big": {"id": file_id, "local": local},
    }


class PhotoFileTest(unittest.TestCase):
    def test_big_file_is_preferred(self) -> None:
        self.assertEqual(avatar.photo_file(photo(3))["id"], 3)

    def test_small_file_without_a_big_one(self) -> None:
        self.assertEqual(avatar.photo_file({"small": {"id": 2}})["id"], 2)

    def test_no_photo(self) -> None:
        self.assertEqual(avatar.photo_file(None), {})
        self.assertEqual(avatar.photo_file({}), {})


class LayoutTest(unittest.TestCase):
    def test_rows_are_at_most_half_of_the_screen(self) -> None:
        with patch.object(config, "AVATAR_ROWS", 12):
            self.assertEqual(avatar.image_rows(40), 12)
            self.assertEqual(avatar.image_rows(10), 5)
            self.assertEqual(avatar.image_rows(1), 0)

    def test_text_that_fits_is_all_shown(self) -> None:
        self.assertEqual(avatar.split_text("a\nb", 20, 2), (["a", "b"], []))

    def test_lines_that_do_not_fit_are_left_over(self) -> None:
        shown, rest = avatar.split_text("a\nb\nc\nd", 20, 2)
        self.assertEqual((shown, rest), (["a", "b"], ["c", "d"]))

    def test_long_line_takes_as_many_rows_as_it_wraps_to(self) -> None:
        shown, rest = avatar.split_text("one two three\nend", 8, 3)
        self.assertEqual((shown, rest), (["one two", "three", "end"], []))

    def test_long_line_is_not_cut_in_the_middle(self) -> None:
        shown, rest = avatar.split_text("a\none two three\nend", 8, 2)
        self.assertEqual((shown, rest), (["a"], ["one two three", "end"]))


class ShowTest(unittest.TestCase):
    def show(
        self,
        text: str = INFO,
        key: str = " ",
        code: int = 0,
        cmd: str = ICAT,
        size: tuple[int, int] = (80, 24),
    ) -> tuple[str, str, MagicMock]:
        out = io.StringIO()
        run = MagicMock()
        run.return_value.returncode = code
        with (
            patch.object(config, "AVATAR_CMD", cmd),
            patch.object(config, "AVATAR_ROWS", 12),
            patch.object(avatar.shutil, "get_terminal_size") as get_size,
            patch.object(avatar.subprocess, "run", run),
            patch.object(avatar, "read_key", return_value=key),
            patch.object(avatar.sys, "stdout", out),
            patch("builtins.input"),
        ):
            get_size.return_value = os.terminal_size(size)
            rest = avatar.show("/tmp/my photo.jpg", text)
        return rest, out.getvalue(), run

    def test_command_gets_the_quoted_path_and_the_space_for_the_photo(self) -> None:
        _, _, run = self.show()
        self.assertEqual(
            run.call_args[0][0], "icat --place 80x12@0x0 '/tmp/my photo.jpg'"
        )

    def test_text_starts_below_the_photo_and_the_rest_is_returned(self) -> None:
        rest, out, _ = self.show()
        self.assertTrue(out.startswith(avatar.ALT_SCREEN + avatar.CLEAR))
        self.assertIn("\x1b[13;1Hline 1\r\nline 2\r\n", out)
        self.assertIn("line 11\x1b[24;1H", out)
        self.assertNotIn("line 12", out)
        self.assertIn(avatar.MORE, out)
        self.assertTrue(out.endswith(avatar.CLEAR + avatar.MAIN_SCREEN))
        self.assertEqual(rest.split("\n")[0], "line 12")
        self.assertEqual(rest.split("\n")[-1], "line 30")

    def test_short_text_leaves_nothing_for_the_pager(self) -> None:
        rest, out, _ = self.show(text="Bro: online\nUsername: bro")
        self.assertEqual(rest, "")
        self.assertIn("Bro: online\r\nUsername: bro", out)
        self.assertIn(avatar.CLOSE, out)
        self.assertNotIn(avatar.MORE, out)

    def test_q_and_escape_close_without_the_pager(self) -> None:
        for key in ("q", "\x1b", ""):
            self.assertEqual(self.show(key=key)[0], "", repr(key))

    def test_arrow_key_goes_on_to_the_pager(self) -> None:
        self.assertTrue(self.show(key="\x1b[B")[0].startswith("line 12"))

    def test_small_screen_gives_the_photo_half_of_it(self) -> None:
        rest, out, run = self.show(size=(40, 10))
        self.assertIn("--place 40x5@0x0", run.call_args[0][0])
        self.assertIn("\x1b[6;1Hline 1\r\n", out)
        self.assertTrue(rest.startswith("line 5\n"))

    def test_control_chars_do_not_reach_the_terminal(self) -> None:
        _, out, _ = self.show(text="Evil\x1b[2Jname\x07\tx\x9b1m")
        self.assertIn("Evil [2Jname  x 1m", out)

    def test_failed_command_leaves_all_the_text_for_the_pager(self) -> None:
        rest, out, _ = self.show(code=1)
        self.assertEqual(rest, INFO)
        self.assertNotIn("line 1", out)
        self.assertTrue(out.endswith(avatar.CLEAR + avatar.MAIN_SCREEN))

    def test_command_with_an_unknown_field_is_not_run(self) -> None:
        rest, out, run = self.show(cmd="icat {path}")
        self.assertEqual((rest, out), (INFO, ""))
        run.assert_not_called()

    def test_screen_too_small_for_a_photo(self) -> None:
        rest, out, run = self.show(size=(80, 1))
        self.assertEqual((rest, out), (INFO, ""))
        run.assert_not_called()


class PhotoPathTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tg = MagicMock()
        self.model = Model(self.tg)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = os.path.join(folder.name, "photo.jpg")
        with open(self.path, "wb"):
            pass

    def downloaded(self, path: str, done: bool = True) -> None:
        local = {"path": path, "is_downloading_completed": done}
        self.tg.download_file.return_value.error = False
        self.tg.download_file.return_value.update = {"id": 3, "local": local}

    def test_file_on_disk_is_not_downloaded_again(self) -> None:
        path = self.model.photo_path(photo(path=self.path, done=True))
        self.assertEqual(path, self.path)
        self.tg.download_file.assert_not_called()

    def test_photo_is_downloaded(self) -> None:
        self.downloaded(self.path)
        self.assertEqual(self.model.photo_path(photo(3)), self.path)
        self.tg.download_file.assert_called_once_with(3, priority=32, synchronous=True)

    def test_file_removed_from_disk_is_downloaded_again(self) -> None:
        self.downloaded(self.path)
        gone = photo(3, path="/nonexistent/photo.jpg", done=True)
        self.assertEqual(self.model.photo_path(gone), self.path)

    def test_no_photo(self) -> None:
        self.assertEqual(self.model.photo_path(None), "")
        self.assertEqual(self.model.photo_path({}), "")
        self.tg.download_file.assert_not_called()

    def test_slow_download_gives_no_photo(self) -> None:
        self.tg.download_file.return_value.wait.side_effect = TimeoutError
        self.assertEqual(self.model.photo_path(photo(3)), "")

    def test_failed_or_unfinished_download_gives_no_photo(self) -> None:
        self.downloaded(self.path, done=False)
        self.assertEqual(self.model.photo_path(photo(3)), "")
        self.tg.download_file.return_value.error = True
        self.assertEqual(self.model.photo_path(photo(3)), "")


class SenderPhotoTest(unittest.TestCase):
    def setUp(self) -> None:
        self.model = Model(MagicMock())
        self.model.users.users[5] = {"id": 5, "profile_photo": photo(3)}
        self.model.users.users[6] = {"id": 6}
        self.model.chats.chats = [{"id": -100, "photo": photo(9)}, {"id": -200}]
        self.model.chats.inactive_chats = {-300: {"id": -300, "photo": photo(7)}}

    def test_user(self) -> None:
        self.assertEqual(self.model.sender_photo(5), photo(3))
        self.assertIsNone(self.model.sender_photo(6))

    def test_chat(self) -> None:
        self.assertEqual(self.model.sender_photo(-100), photo(9))
        self.assertEqual(self.model.sender_photo(-300), photo(7))
        self.assertIsNone(self.model.sender_photo(-200))
        self.assertIsNone(self.model.sender_photo(-400))


class ShowInfoTest(unittest.TestCase):
    def info(
        self, cmd: str | None, path: str = "/tmp/a.jpg", rest: str = "rest"
    ) -> tuple[MagicMock, MagicMock, MagicMock]:
        model = MagicMock()
        model.photo_path.return_value = path
        ctrl = make_controller(model=model)
        shown = MagicMock()
        with (
            patch.object(config, "AVATAR_CMD", cmd),
            patch.object(controllers, "suspend") as suspend,
            patch.object(controllers.avatar, "show", return_value=rest) as show,
        ):
            suspend.return_value.__enter__.return_value = shown
            ctrl.show_info("all the info", photo(3))
        return model, show, shown.run_with_input

    def test_only_the_pager_by_default(self) -> None:
        model, show, pager = self.info(None)
        model.photo_path.assert_not_called()
        show.assert_not_called()
        pager.assert_called_once_with(config.VIEW_TEXT_CMD, "all the info")

    def test_photo_first_and_the_rest_in_the_pager(self) -> None:
        model, show, pager = self.info(ICAT)
        model.photo_path.assert_called_once_with(photo(3))
        show.assert_called_once_with("/tmp/a.jpg", "all the info")
        pager.assert_called_once_with(config.VIEW_TEXT_CMD, "rest")

    def test_no_pager_when_all_the_info_was_shown(self) -> None:
        _, show, pager = self.info(ICAT, rest="")
        show.assert_called_once()
        pager.assert_not_called()

    def test_only_the_pager_without_a_photo(self) -> None:
        _, show, pager = self.info(ICAT, path="")
        show.assert_not_called()
        pager.assert_called_once_with(config.VIEW_TEXT_CMD, "all the info")

    def test_chat_info_shows_the_photo_of_the_chat(self) -> None:
        model = MagicMock()
        model.chats.chats = [{"id": -100, "photo": photo(9)}]
        model.current_chat = 0
        model.get_chat_info.return_value = {"Group": "3 members"}
        model.group_members.return_value = []
        ctrl = make_controller(model=model)
        with patch.object(ctrl, "show_info") as show_info:
            ctrl.show_chat_info()
        show_info.assert_called_once_with("Group: 3 members", photo(9))

    def test_user_info_shows_the_photo_of_the_msg_sender(self) -> None:
        model = MagicMock()
        model.current_msg = {"sender_id": {"user_id": 5}}
        model.get_user_info.return_value = {"Bro": "online", "Bio": ""}
        model.sender_photo.return_value = photo(3)
        ctrl = make_controller(model=model)
        with patch.object(ctrl, "show_info") as show_info:
            ctrl.show_user_info()
        model.sender_photo.assert_called_once_with(5)
        show_info.assert_called_once_with("Bro: online", photo(3))


class ChatPhotoUpdateTest(unittest.TestCase):
    def test_new_photo_replaces_the_old_one(self) -> None:
        model = Model(MagicMock())
        model.chats.chats = [{"id": -100, "order": 1, "photo": photo(3)}]
        ctrl = make_controller(model=model)
        update = {"@type": "updateChatPhoto", "chat_id": -100, "photo": photo(9)}
        update_chat_photo(ctrl, update)
        self.assertEqual(model.chats.chats[0]["photo"], photo(9))
        update_chat_photo(ctrl, {"@type": "updateChatPhoto", "chat_id": -100})
        self.assertIsNone(model.chats.chats[0]["photo"])


if __name__ == "__main__":
    unittest.main()
