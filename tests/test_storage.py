import unittest
from typing import Any
from unittest.mock import MagicMock, call, patch

from tg import config, storage
from tg.controllers import Controller, chat_handler, msg_handler
from tg.msg import MsgProxy
from tg.tdlib import Tdlib
from tg.update_handlers import update_file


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
        self.assertEqual(
            set(kwargs["file_types"]),
            {t for _, _, types, _ in storage.usage(stats()) for t in types},
        )

    def test_unknown_pick_clears_nothing(self) -> None:
        ctrl, tg, patcher = controller("y", "vid")
        ctrl.storage_usage()
        patcher.stop()
        tg.optimize_storage.assert_not_called()

    def test_slow_stats_show_an_error(self) -> None:
        ctrl, tg, patcher = controller("y", "all")
        tg.get_storage_statistics.return_value.wait.side_effect = TimeoutError
        error = MagicMock()
        ctrl.present_error = error
        ctrl.storage_usage()
        patcher.stop()
        error.assert_called_once()
        tg.optimize_storage.assert_not_called()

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
    def limit(self, size: Any, days: float | None, times: list[float]) -> MagicMock:
        ctrl = Controller.__new__(Controller)
        tg = MagicMock()
        ctrl.tg = tg
        ctrl.cache_checked = float("-inf")
        with (
            patch.object(config, "CACHE_SIZE", size),
            patch.object(config, "KEEP_MEDIA", days),
        ):
            for now in times:
                with patch("tg.controllers.time.monotonic", return_value=now):
                    ctrl.limit_cache()
        return tg

    def test_checks_at_most_once_an_hour(self) -> None:
        tg = self.limit("2GB", 7, [10_000.0, 10_001.0, 13_700.0])
        week = 7 * 24 * 60 * 60
        self.assertEqual(
            tg.optimize_storage.call_args_list, [call(2 * 10**9, ttl=week)] * 2
        )

    def test_no_size_limit_keeps_size_unbounded(self) -> None:
        tg = self.limit(None, 7, [0.0])
        size = tg.optimize_storage.call_args.args[0]
        self.assertGreater(size, 10**15)

    def test_huge_keep_media_fits_int32(self) -> None:
        for days in (10**6, float("inf")):
            tg = self.limit(None, days, [0.0])
            self.assertLessEqual(tg.optimize_storage.call_args.kwargs["ttl"], 2**31 - 1)

    def test_no_limits_or_bad_values_do_nothing(self) -> None:
        for size in (None, "lots", "0GB", "-1GB", 5, "infGB"):
            tg = self.limit(size, None, [0.0])
            tg.optimize_storage.assert_not_called()


class OptimizeStorageTest(unittest.TestCase):
    def test_default_payload_never_uses_tdlib_defaults(self) -> None:
        tdlib = Tdlib.__new__(Tdlib)
        with patch.object(Tdlib, "_send_data") as send:
            tdlib.optimize_storage(10**9)
        data = send.call_args.args[0]
        self.assertEqual(data["size"], 10**9)
        self.assertEqual(data["ttl"], 2**31 - 1)
        self.assertEqual(data["count"], 2**31 - 1)
        self.assertEqual(data["immunity_delay"], 60 * 60)
        self.assertEqual(data["file_types"], [])


class ForgetFileTest(unittest.TestCase):
    def test_deleted_file_is_no_longer_downloaded(self) -> None:
        audio = {
            "id": 7,
            "content": {
                "@type": "messageAudio",
                "audio": {
                    "audio": {
                        "id": 70,
                        "local": {"path": "/x.mp3", "is_downloading_completed": True},
                    }
                },
            },
        }
        controller = MagicMock()
        controller.model.downloads = {}
        controller.model.msgs.msgs = {5: {7: audio}}
        local = {"path": "", "is_downloading_completed": False}
        update_file(controller, {"file": {"id": 70, "local": local}})
        self.assertFalse(MsgProxy(audio).is_downloaded)
        controller.render_msgs_of.assert_called_once_with(5)

    def test_odd_msgs_do_not_stop_the_sweep(self) -> None:
        sticker = {"id": 6, "content": {"@type": "messageSticker", "sticker": {}}}
        audio = {
            "id": 7,
            "content": {
                "@type": "messageAudio",
                "audio": {
                    "audio": {
                        "id": 70,
                        "local": {"path": "/x.mp3", "is_downloading_completed": True},
                    }
                },
            },
        }
        controller = MagicMock()
        controller.model.downloads = {}
        controller.model.msgs.msgs = {5: {6: sticker, 7: audio}}
        local = {"path": "", "is_downloading_completed": False}
        update_file(controller, {"file": {"id": 70, "local": local}})
        self.assertFalse(MsgProxy(audio).is_downloaded)

    def test_download_in_unloaded_chat_checks_the_cache(self) -> None:
        controller = MagicMock()
        controller.model.downloads = {70: (5, 7)}
        controller.model.msgs.msgs = {}
        local = {"path": "/v.oga", "is_downloading_completed": True}
        update_file(controller, {"file": {"id": 70, "local": local}})
        controller.limit_cache.assert_called_once_with()

    def test_finished_download_checks_the_cache(self) -> None:
        voice = {
            "id": 7,
            "content": {
                "@type": "messageVoiceNote",
                "voice_note": {"voice": {"id": 70, "local": {}}},
            },
        }
        controller = MagicMock()
        controller.pending_play = None
        controller.model.downloads = {70: (5, 7)}
        controller.model.msgs.msgs = {5: {7: voice}}
        local = {"path": "/v.oga", "is_downloading_completed": True}
        update_file(controller, {"file": {"id": 70, "local": local}})
        controller.limit_cache.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
