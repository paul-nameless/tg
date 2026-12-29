import os
import tempfile
import unittest
from typing import Any
from unittest.mock import MagicMock, patch

from tests.helpers import make_controller
from tg import config, controllers, images, utils
from tg.convert import ConvertError
from tg.images import Images, Thumb
from tg.models import Model

PHOTO = {"small": {"id": 2}, "big": {"id": 3}}


class ProfileTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tg = MagicMock()
        self.images = Images(self.tg)
        self.images.enabled = True
        self.convert = MagicMock(return_value=b"pixels")
        self.images.converter = MagicMock(convert=self.convert)
        self.result = self.tg.download_file.return_value
        self.result.error = False
        self.result.update = {
            "local": {"path": "/a.jpg", "is_downloading_completed": True}
        }
        for name, value in (("cell_size", (10, 20)), ("log", None)):
            patcher = patch.object(images, name, MagicMock(return_value=value))
            patcher.start()
            self.addCleanup(patcher.stop)

    def profile(self, photo: dict[str, Any] | None = PHOTO) -> Thumb | None:
        size = os.terminal_size((80, 24))
        with patch.object(images.shutil, "get_terminal_size", return_value=size):
            return self.images.profile(photo)

    def test_big_photo_fits_image_rows(self) -> None:
        self.assertEqual(self.profile(), Thumb(b"pixels", (20, 10), (10, 20)))
        self.assertEqual(self.tg.download_file.call_args[0][0], 3)
        self.assertEqual(self.convert.call_args[0][:3], ("/a.jpg", 200, 200))

    def test_slow_failed_or_broken_photo_is_not_shown(self) -> None:
        self.convert.side_effect = ConvertError
        self.assertIsNone(self.profile())
        self.result.wait.side_effect = TimeoutError
        self.assertIsNone(self.profile())
        self.result.wait.assert_called_with(images.PROFILE_TIMEOUT)

    def test_nothing_is_downloaded_without_photo_or_images(self) -> None:
        self.assertIsNone(self.profile(None))
        self.images.enabled = False
        self.assertIsNone(self.profile())
        self.tg.download_file.assert_not_called()

    def test_photo_of_user_and_chat(self) -> None:
        model = Model(self.tg)
        model.users.users[5] = {"id": 5, "profile_photo": PHOTO}
        chat = MagicMock(error=False, update={"photo": PHOTO})
        self.tg.get_chat.return_value = chat
        self.assertEqual(model.profile_photo(5), PHOTO)
        self.assertEqual(model.profile_photo(-100), PHOTO)
        chat.wait.side_effect = TimeoutError
        self.assertIsNone(model.profile_photo(-100))


class ShowInfoTest(unittest.TestCase):
    def show(self, thumb: Thumb | None, less: bool = True) -> tuple[Any, list[str]]:
        view = MagicMock()
        view.msgs.images.profile.return_value = thumb
        ctrl = make_controller(view=view)
        written: list[str] = []
        with (
            patch.object(controllers, "suspend") as suspend,
            patch.object(controllers, "is_less", return_value=less),
            patch.object(utils, "write_terminal", written.append),
        ):
            run = suspend.return_value.__enter__.return_value.run_with_input
            run.side_effect = lambda *_: written.append("pager")
            ctrl.show_info("Bro: \x1b[2Jonline\nBio: \x9b1mhi", 5)
        return run.call_args[0], written

    def test_photo_above_text_without_control_chars(self) -> None:
        with patch.object(config, "VIEW_TEXT_CMD", "less -S | cat"):
            (cmd, text), written = self.show(Thumb(b"pixels", (2, 1), (10, 20)))
        self.assertEqual(cmd, f"{images.LESS_ENV} less -RX -S | cat")
        row = f"\x1b[38;5;56m{images.cells(0, 2)}\x1b[m\n"
        self.assertEqual(text, row + "Bro:  [2Jonline\nBio:  1mhi")
        opened, pager, closed = written
        self.assertIn("i=56,", opened)
        self.assertEqual(pager, "pager")
        self.assertEqual(closed, images.delete(56) + "\x1b[?1049l")

    def test_only_the_pager_without_photo_or_less(self) -> None:
        thumb = Thumb(b"pixels", (2, 1), (10, 20))
        expected = (config.VIEW_TEXT_CMD, "Bro: \x1b[2Jonline\nBio: \x9b1mhi")
        for shown in (self.show(None), self.show(thumb, less=False)):
            self.assertEqual(shown, (expected, ["pager"]))

    def test_only_real_less_can_show_photos(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            for name in ("less", "busybox"):
                path = os.path.join(folder, name)
                with open(path, "w"):
                    os.chmod(path, 0o755)
            self.assertTrue(utils.is_less(f"{folder}/less -S"))
            os.remove(f"{folder}/less")
            os.symlink(f"{folder}/busybox", f"{folder}/less")
            self.assertFalse(utils.is_less(f"{folder}/less"))
        self.assertFalse(utils.is_less(""))
