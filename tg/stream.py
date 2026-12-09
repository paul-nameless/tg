import hmac
import logging
import os
import re
import secrets
import threading
import time
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, cast

from tg.tdlib import Tdlib, result_update

log = logging.getLogger(__name__)

AHEAD = 1024 * 1024
CHUNK = 64 * 1024
PRIORITY = 32
STALL_SECONDS = 60
RETRY_SECONDS = 1.0
REFRESH_SECONDS = 5.0
TDLIB_TIMEOUT = 10
RANGE = re.compile(r"bytes=([0-9]+)-([0-9]*)$")
PATH = re.compile(r"/([^/]+)/([0-9]+)")
EMPTY: dict[str, Any] = {}


class Stream:
    def __init__(self, tg: Tdlib) -> None:
        self.tg = tg
        self.token = secrets.token_urlsafe(16)
        self.cond = threading.Condition()
        self.server: Server | None = None
        self.current: int | None = None
        self.files: dict[int, dict[str, Any]] = {}
        self.requests: dict[int, int] = {}
        self.wanted: dict[int, int] = {}
        self.updates: dict[int, int] = {}
        self.failed = False
        self.on_error: Callable[[], None] = lambda: None
        self.keep: Callable[[int], bool] = lambda file_id: False

    def url(self, file_id: int) -> str:
        with self.cond:
            if self.server is None:
                self.server = Server(self)
                threading.Thread(target=self.server.serve_forever, daemon=True).start()
            port = self.server.server_address[1]
            same = self.current == file_id
        if not same:
            self.stop()
        with self.cond:
            self.current, self.failed = file_id, False
        return f"http://127.0.0.1:{port}/{self.token}/{file_id}"

    def stop(self) -> None:
        with self.cond:
            file_id, self.current = self.current, None
            if file_id is None:
                return
            self.files.pop(file_id, None)
            self.wanted.pop(file_id, None)
            self.cond.notify_all()
        keep = self.keep(file_id)
        log.info("Stop streaming file_id=%s, keep downloading: %s", file_id, keep)
        if keep:
            self.tg.download_file(file_id=file_id)
        else:
            self.tg.cancel_download_file(file_id)

    def update(self, file: dict[str, Any]) -> None:
        with self.cond:
            if file.get("id") == self.current:
                self.files[file["id"]] = file
                self.updates[file["id"]] = self.updates.get(file["id"], 0) + 1
                self.cond.notify_all()

    def file_id(self, path: str) -> int | None:
        match = PATH.fullmatch(path)
        if not match:
            return None
        if not hmac.compare_digest(match.group(1).encode(), self.token.encode()):
            return None
        file_id = int(match.group(2))
        with self.cond:
            ok = file_id == self.current and not self.failed
        return file_id if ok else None

    def download(self, file_id: int, offset: int, wait: bool = True) -> dict[str, Any]:
        with self.cond:
            if file_id != self.current:
                return {}
            self.wanted[file_id] = offset + AHEAD
            updates = self.updates.get(file_id, 0)
        result = self.tg.download_file(
            file_id=file_id, priority=PRIORITY, offset=offset, limit=AHEAD
        )
        if not wait:
            return {}
        try:
            result.wait(TDLIB_TIMEOUT)
        except TimeoutError:
            log.warning("TDLib didn't answer downloadFile for file_id=%s", file_id)
            return {}
        file = result_update(result)
        with self.cond:
            fresh = self.updates.get(file_id, 0) == updates
            if file and fresh and file_id == self.current:
                self.files[file_id] = file
                self.cond.notify_all()
        return file

    def serve(self, req: BaseHTTPRequestHandler) -> None:
        file_id = self.file_id(req.path)
        if file_id is None:
            return req.send_error(404)
        match = RANGE.match(req.headers.get("Range") or "")
        start = int(match.group(1)) if match else 0
        with self.cond:
            request = self.requests[file_id] = self.requests.get(file_id, 0) + 1
            self.cond.notify_all()
        size = self.download(file_id, start).get("size", 0)
        if not size:
            self.fail(file_id, request)
            return req.send_error(503)
        end = size - 1
        if match and match.group(2):
            end = min(end, int(match.group(2)))
        if start > end:
            req.send_response(416)
            req.send_header("Content-Range", f"bytes */{size}")
            return req.end_headers()
        req.send_response(206 if match else 200)
        req.send_header("Content-Type", "application/octet-stream")
        req.send_header("Accept-Ranges", "bytes")
        req.send_header("Content-Length", str(end - start + 1))
        if match:
            req.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        req.end_headers()
        try:
            self.send(req, file_id, request, start, end)
        except OSError:
            log.debug("Client left file_id=%s", file_id)

    def send(
        self,
        req: BaseHTTPRequestHandler,
        file_id: int,
        request: int,
        pos: int,
        end: int,
    ) -> None:
        fd, retried = -1, False
        try:
            while pos <= end:
                ready = self.ready(file_id, request, pos)
                if ready is None:
                    return
                path, count = ready
                if fd < 0:
                    try:
                        fd = os.open(path, os.O_RDONLY)
                    except OSError:
                        if retried:
                            log.warning("Can't open %s", path)
                            return self.fail(file_id, request)
                        retried = True
                        self.download(file_id, pos)
                        continue
                data = os.pread(fd, min(CHUNK, count, end + 1 - pos), pos)
                if not data:
                    return self.fail(file_id, request)
                req.wfile.write(data)
                pos += len(data)
        finally:
            if fd >= 0:
                os.close(fd)

    def ready(self, file_id: int, request: int, pos: int) -> tuple[str, int] | None:
        asked = time.monotonic()
        stall, progress = asked + STALL_SECONDS, -1
        while True:
            with self.cond:
                if self.requests.get(file_id) != request or self.current != file_id:
                    return None
                file = self.files.get(file_id, EMPTY)
                wanted = self.wanted.get(file_id, 0)
            path, count = readable(file, pos)
            local = file.get("local", {})
            if count > 0:
                done = local.get("is_downloading_completed")
                size = file.get("size", 0)
                if not done and wanted - pos < AHEAD // 2 and wanted < size:
                    self.download(file_id, pos, wait=False)
                return path, count
            now = time.monotonic()
            if local.get("downloaded_size", 0) != progress:
                stall, progress = now + STALL_SECONDS, local.get("downloaded_size", 0)
            if now >= stall:
                self.fail(file_id, request)
                return None
            idle = now - asked
            if idle >= REFRESH_SECONDS or (
                idle >= RETRY_SECONDS and not fetching(file, pos, wanted)
            ):
                asked = now
                if not self.download(file_id, pos):
                    self.fail(file_id, request)
                    return None
            with self.cond:
                if self.files.get(file_id, EMPTY) is file:
                    self.cond.wait(RETRY_SECONDS)

    def fail(self, file_id: int, request: int) -> None:
        with self.cond:
            if self.requests.get(file_id) != request or self.current != file_id:
                return
            self.failed = True
        log.warning("Streaming failed for file_id=%s", file_id)
        self.on_error()


def fetching(file: dict[str, Any], pos: int, wanted: int) -> bool:
    local = file.get("local", {})
    active = local.get("is_downloading_active", False)
    return active and local.get("download_offset", 0) <= pos < wanted


def readable(file: dict[str, Any], pos: int) -> tuple[str, int]:
    local = file.get("local", {})
    path = local.get("path", "")
    if not path:
        return "", 0
    if local.get("is_downloading_completed"):
        return path, file.get("size", 0) - pos
    start = local.get("download_offset", 0)
    end = start + local.get("downloaded_prefix_size", 0)
    return path, end - pos if start <= pos < end else 0


class Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        cast(Server, self.server).stream.serve(self)

    def log_message(self, format: str, *args: Any) -> None:
        log.debug(format, *args)


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, stream: Stream) -> None:
        super().__init__(("127.0.0.1", 0), Handler)
        self.stream = stream
