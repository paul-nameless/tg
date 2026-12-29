import contextlib
import http.client
import os
import select
import socket
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any
from unittest.mock import MagicMock, patch

from tg import stream as stream_module
from tg.stream import AHEAD, PRIORITY, Stream, readable

DATA = bytes(range(256)) * 64
SIZE = len(DATA)


def file_state(
    path: str,
    offset: int = 0,
    prefix: int = 0,
    done: bool = False,
    active: bool = True,
) -> dict[str, Any]:
    return {
        "id": 7,
        "size": SIZE,
        "local": {
            "path": path,
            "is_downloading_active": active and not done,
            "is_downloading_completed": done,
            "download_offset": offset,
            "downloaded_prefix_size": prefix,
        },
    }


def result(update: dict[str, Any] | None) -> MagicMock:
    res = MagicMock()
    res.error = update is None
    res.update = update
    return res


class StreamTest(unittest.TestCase):
    stream = Stream(MagicMock())

    @classmethod
    def tearDownClass(cls) -> None:
        if server := cls.stream.server:
            port = server.server_address[1]
            stop = threading.Thread(target=server.shutdown)
            stop.start()
            while stop.is_alive():
                with contextlib.suppress(OSError):
                    socket.create_connection(("127.0.0.1", port), 1).close()
                stop.join(0.01)
            server.server_close()

    def setUp(self) -> None:
        fd, self.path = tempfile.mkstemp()
        os.write(fd, DATA)
        os.close(fd)
        self.addCleanup(os.remove, self.path)
        retry = patch.object(stream_module, "RETRY_SECONDS", 0.01)
        retry.start()
        self.addCleanup(retry.stop)
        self.tg = MagicMock()
        self.state = file_state(self.path, done=True)
        self.tg.download_file.side_effect = lambda **kw: result(self.state)
        self.stream.stop()
        self.stream.tg = self.tg
        self.on_error = MagicMock()
        self.stream.on_error = self.on_error
        self.addCleanup(self.stream.stop)

    def get(self, url: str, start: int | None = None) -> tuple[int, dict, bytes]:
        req = urllib.request.Request(url)
        if start is not None:
            req.add_header("Range", f"bytes={start}-")
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, dict(resp.headers), resp.read()
        except urllib.error.HTTPError as e:
            return e.code, dict(e.headers), b""

    def test_serves_a_range_of_a_downloaded_file(self) -> None:
        url = self.stream.url(7)
        self.assertTrue(url.startswith("http://127.0.0.1:"))
        status, headers, body = self.get(url, 1000)
        self.assertEqual(status, 206)
        self.assertEqual(headers["Content-Range"], f"bytes 1000-{SIZE - 1}/{SIZE}")
        self.assertEqual(headers["Accept-Ranges"], "bytes")
        self.assertEqual(body, DATA[1000:])
        self.tg.download_file.assert_called_with(
            file_id=7, priority=PRIORITY, offset=1000, limit=AHEAD
        )
        status, _, body = self.get(url)
        self.assertEqual((status, body), (200, DATA))
        self.assertEqual(self.get(url, SIZE)[0], 416)

    def test_rejects_wrong_token_and_other_files(self) -> None:
        url = self.stream.url(7)
        self.assertEqual(self.get(url.replace(self.stream.token, "x" * 22))[0], 404)
        self.assertEqual(self.get(url[:-1] + "8")[0], 404)
        self.stream.stop()
        self.assertEqual(self.get(url)[0], 404)

    def test_waits_for_parts_at_the_offset(self) -> None:
        self.state = file_state("")
        url = self.stream.url(7)

        req = urllib.request.Request(url, headers={"Range": "bytes=4096-"})
        with urllib.request.urlopen(req, timeout=5) as resp:
            self.assertEqual(resp.status, 206)
            self.assert_nothing_to_read(resp)
            self.stream.update(file_state(self.path, 0, 2048))
            self.assert_nothing_to_read(resp)
            self.stream.update(file_state(self.path, 4096, 2048))
            self.assertEqual(resp.read(2048), DATA[4096:6144])
            self.assert_nothing_to_read(resp)
            self.stream.update(file_state(self.path, 4096, SIZE - 4096))
            self.assertEqual(resp.read(), DATA[6144:])

    def assert_nothing_to_read(self, resp: http.client.HTTPResponse) -> None:
        self.assertEqual(select.select([resp], [], [], 0.03)[0], [])

    def test_switching_files_cancels_the_old_download(self) -> None:
        self.stream.url(7)
        self.stream.url(7)
        self.tg.cancel_download_file.assert_not_called()
        self.stream.url(8)
        self.tg.cancel_download_file.assert_called_once_with(7)
        self.stream.stop()
        self.tg.cancel_download_file.assert_called_with(8)
        self.stream.stop()
        self.assertEqual(self.tg.cancel_download_file.call_count, 2)

    def test_download_error_fails_fast(self) -> None:
        self.state = None
        url = self.stream.url(7)
        self.assertEqual(self.get(url, 0)[0], 503)
        self.on_error.assert_called_once()
        self.assertEqual(self.get(url, 0)[0], 404)

    def test_stalled_download_closes_the_stream(self) -> None:
        self.state = file_state(self.path, 0, 1000)
        url = self.stream.url(7)
        with patch.object(stream_module, "STALL_SECONDS", 0.05):
            status, body = self.get_partial(url)
        self.assertEqual((status, body), (206, DATA[:1000]))
        self.on_error.assert_called_once()

    def get_partial(
        self, url: str, on_open: Callable[[], None] = lambda: None
    ) -> tuple[int, bytes]:
        req = urllib.request.Request(url, headers={"Range": "bytes=0-"})
        with urllib.request.urlopen(req, timeout=5) as resp:
            on_open()
            body = b""
            with contextlib.suppress(http.client.IncompleteRead):
                while chunk := resp.read(1024):
                    body += chunk
            return resp.status, body

    def test_stale_request_stops_when_a_newer_one_comes(self) -> None:
        self.state = file_state(self.path, 0, 0)
        url = self.stream.url(7)
        out: list[tuple[int, bytes]] = []
        opened = threading.Event()
        first = threading.Thread(
            target=lambda: out.append(self.get_partial(url, opened.set))
        )
        first.start()
        self.assertTrue(opened.wait(5))
        self.state = file_state(self.path, done=True)
        self.assertEqual(self.get(url, 100)[2], DATA[100:])
        first.join(3)
        self.assertEqual(out, [(206, b"")])
        self.on_error.assert_not_called()

    def test_stop_keeps_a_full_download_going(self) -> None:
        self.stream.keep = lambda file_id: file_id == 7
        self.addCleanup(setattr, self.stream, "keep", lambda file_id: False)
        self.stream.url(7)
        self.stream.stop()
        self.tg.download_file.assert_called_once_with(file_id=7)
        self.tg.cancel_download_file.assert_not_called()

    def test_tdlib_timeout_fails(self) -> None:
        res = MagicMock()
        res.wait.side_effect = TimeoutError
        self.tg.download_file.side_effect = lambda **kw: res
        url = self.stream.url(7)
        self.assertEqual(self.get(url, 0)[0], 503)
        self.on_error.assert_called_once()

    def test_older_result_does_not_replace_a_newer_update(self) -> None:
        newer = file_state(self.path, done=True)

        def download(**kw: Any) -> MagicMock:
            self.stream.update(newer)
            return result(file_state(self.path, 0, 0))

        self.tg.download_file.side_effect = download
        self.stream.url(7)
        self.stream.download(7, 0)
        self.assertIs(self.stream.files[7], newer)

    def test_reads_ahead_while_sending(self) -> None:
        self.state = file_state(self.path, 0, SIZE)
        url = self.stream.url(7)
        with (
            patch.object(stream_module, "AHEAD", 4096),
            patch.object(stream_module, "CHUNK", 1024),
        ):
            self.assertEqual(self.get(url, 0)[2], DATA)
        offsets = [c.kwargs["offset"] for c in self.tg.download_file.call_args_list]
        self.assertGreater(len(offsets), 2)
        self.assertEqual(offsets, sorted(offsets))

    def test_inactive_download_is_asked_again(self) -> None:
        states = iter([file_state("", active=False), file_state(self.path, done=True)])
        self.tg.download_file.side_effect = lambda **kw: result(next(states))
        url = self.stream.url(7)
        self.assertEqual(self.get(url, 10)[2], DATA[10:])
        self.on_error.assert_not_called()

    def test_bad_ranges(self) -> None:
        url = self.stream.url(7)
        req = urllib.request.Request(url, headers={"Range": "bytes=50-10"})
        with self.assertRaises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(req, timeout=5)
        self.assertEqual(e.exception.code, 416)
        self.assertIsNone(self.stream.file_id(f"/{self.stream.token}/\u00b2"))


class ReadableTest(unittest.TestCase):
    def test_prefix_counts_from_the_download_offset(self) -> None:
        state = file_state("/p", offset=1000, prefix=500)
        self.assertEqual(readable(state, 999), ("/p", 0))
        self.assertEqual(readable(state, 1000), ("/p", 500))
        self.assertEqual(readable(state, 1499), ("/p", 1))
        self.assertEqual(readable(state, 1500), ("/p", 0))
        self.assertEqual(readable(file_state("", 0, 500), 0), ("", 0))
        self.assertEqual(readable(file_state("/f", done=True), 100), ("/f", SIZE - 100))
