import unittest
from typing import Any
from unittest.mock import MagicMock, call, patch

from tg import config, storage
from tg.controllers import Controller, chat_handler, msg_handler


def stats() -> dict[str, Any]:
    def item(name: str, size: int) -> dict[str, Any]:
        return {"file_type": {"@type": name}, "size": size, "count": 1}

    return {
        "size": 1600,
        "by_chat": [
            {"chat_id": 1, "by_file_type": [item("fileTypeVideo", 900)]},
            {
                "chat_id": 0,
                "by_file_type": [
                    item("fileTypeVideo", 100),
                    item("fileTypeAudio", 500),
                    item("fileTypeWallpaper", 100),
                    item("fileTypeDocument", 0),
                ],
            },
        ],
    }


class UsageTest(unittest.TestCase):
    def test_groups_types_across_chats_biggest_first(self) -> None:
        rows = [(label, size) for label, _, _, size in storage.usage(stats())]
        self.assertEqual(rows, [("Videos", 1000), ("Music", 500), ("Other", 100)])

    def test_lines_have_bars_and_shares(self) -> None:
        lines = storage.usage_lines(storage.usage(stats()))
        self.assertTrue(lines[0].startswith("Videos\t"))
        self.assertIn("62.5%", lines[0])
        self.assertEqual(lines[0].count("█"), 12)

    def test_zero_size_label(self) -> None:
        self.assertEqual(storage.size_label(0), "0B")


def controller(answer: str | None, picked: str) -> tuple[Controller, MagicMock, Any]:
    ctrl = Controller.__new__(Controller)
    tg = MagicMock()
    tg.get_storage_statistics.return_value.error = False
    tg.get_storage_statistics.return_value.update = stats()
    ctrl.tg = tg
    ctrl.view = MagicMock()
    ctrl.view.status.get_input.return_value = answer
    ctrl.present_info = MagicMock()
    ctrl.present_error = MagicMock()

    def call(cmd: str) -> None:
        out = cmd.rsplit("> ", 1)[1]
        with open(out, "w") as f:
            f.write(picked)

    suspended = MagicMock()
    suspended.__enter__.return_value.call.side_effect = call
    patcher = patch("tg.controllers.suspend", return_value=suspended)
    patcher.start()
    return ctrl, tg, patcher


class StorageUsageTest(unittest.TestCase):
    def test_clear_picked_type_after_yes(self) -> None:
        ctrl, tg, patcher = controller("y", "Music\tMusic ...")
        ctrl.storage_usage()
        patcher.stop()
        tg.optimize_storage.assert_called_once_with(
            0, ttl=0, count=0, immunity_delay=0, file_types=["fileTypeAudio"]
        )

    def test_clear_everything(self) -> None:
        ctrl, tg, patcher = controller("y", "all\tClear entire cache")
        ctrl.storage_usage()
        patcher.stop()
        kwargs = tg.optimize_storage.call_args.kwargs
        self.assertEqual(kwargs["file_types"], [])

    def test_enter_keeps_cache(self) -> None:
        ctrl, tg, patcher = controller("", "Music\tMusic ...")
        ctrl.storage_usage()
        patcher.stop()
        tg.optimize_storage.assert_not_called()

    def test_in_both_palettes(self) -> None:
        from tg.controllers import unbound_chat_commands, unbound_msg_commands

        self.assertIn("storage_usage", unbound_chat_commands)
        self.assertIn("storage_usage", unbound_msg_commands)
        self.assertNotIn("storage_usage", [f.__name__ for f in chat_handler.values()])
        self.assertNotIn("storage_usage", [f.__name__ for f in msg_handler.values()])


class LimitCacheTest(unittest.TestCase):
    def test_checks_at_most_once_an_hour(self) -> None:
        ctrl = Controller.__new__(Controller)
        tg = MagicMock()
        ctrl.tg = tg
        ctrl.cache_checked = float("-inf")
        with patch.object(config, "CACHE_SIZE", "2GB"):
            with patch("tg.controllers.time.monotonic", return_value=10_000.0):
                ctrl.limit_cache()
                ctrl.limit_cache()
            with patch("tg.controllers.time.monotonic", return_value=13_700.0):
                ctrl.limit_cache()
        self.assertEqual(tg.optimize_storage.call_args_list, [call(2 * 10**9)] * 2)

    def test_no_limit_or_bad_value_does_nothing(self) -> None:
        ctrl = Controller.__new__(Controller)
        tg = MagicMock()
        ctrl.tg = tg
        for value in (None, "lots"):
            ctrl.cache_checked = float("-inf")
            with patch.object(config, "CACHE_SIZE", value):
                ctrl.limit_cache()
        tg.optimize_storage.assert_not_called()


if __name__ == "__main__":
    unittest.main()
