import os
import unittest
from tempfile import NamedTemporaryFile, TemporaryDirectory
from unittest.mock import patch

from tg import config, utils


class FileHandlerTest(unittest.TestCase):
    def handler(self, path: str, entry: str = "viewer --image %s") -> str:
        with NamedTemporaryFile("w", suffix=".mailcap") as caps:
            caps.write(f"image/*; {entry}\n")
            caps.flush()
            with patch.object(config, "MAILCAP_FILE", caps.name):
                return utils.get_file_handler(path)

    def test_plain_path(self) -> None:
        self.assertEqual(self.handler("/x/a.jpg"), "viewer --image /x/a.jpg")

    def test_unsafe_name_opens_through_safe_link(self) -> None:
        with TemporaryDirectory() as folder, patch.object(config, "FILES_DIR", folder):
            path = os.path.join(folder, "Shot at 1.2 $(touch x) 'q'.png")
            open(path, "w").close()
            for entry in ("viewer %s", 'viewer "%s"', "viewer '%s'"):
                cmd = self.handler(path, entry)
                link = cmd.split(" ", 1)[1].strip("'\"")
                self.assertNotRegex(link, r"[ $()']")
                self.assertTrue(link.endswith(".png"))
                self.assertTrue(os.path.samefile(link, path))

    def test_link_failure_falls_back_to_open(self) -> None:
        cmd = config.DEFAULT_OPEN.format(file_path="'/x/a b.png'")
        with (
            TemporaryDirectory() as folder,
            patch.object(config, "FILES_DIR", folder),
            patch.object(utils.os, "symlink", side_effect=OSError),
        ):
            self.assertEqual(self.handler("/x/a b.png"), cmd)
        with patch.object(config, "FILES_DIR", "/my files/"):
            self.assertEqual(self.handler("/x/a b.png"), cmd)


if __name__ == "__main__":
    unittest.main()
