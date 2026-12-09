import atexit
import json
import logging
import os
import re
import shlex
import signal
import subprocess
import tempfile
import threading
from collections import OrderedDict
from collections.abc import Callable
from typing import Any

from tg import config, utils
from tg.models import Model
from tg.msg import MsgProxy

log = logging.getLogger(__name__)

DEBOUNCE = 1.0
MAX_CHATS = 50
DEFAULT_TIMEOUT = 300
COMMAND_NOTES = 1_000_000
CONTROL = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|[\x00-\x08\x0b-\x1f\x7f]")
FILE_TYPES = (
    "audio",
    "document",
    "photo",
    "video",
    "recording",
    "voice",
    "animation",
    "sticker",
)

Note = tuple[int | None, str]
Download = Callable[[int, int, int], None]
Job = tuple[int, str, list[int], list[tuple[int, int, int]]]


def clean(text: str) -> str:
    return CONTROL.sub("", text.replace("\t", "    ")).strip("\n")


def parse_line(line: str) -> Note | None:
    line = line.strip()
    if not line:
        return None
    try:
        item = json.loads(line)
    except ValueError:
        log.warning("Hook printed non-JSON line: %.200s", line)
        return None
    if not isinstance(item, dict) or item.get("type") != "note":
        return None
    text = item.get("text")
    msg_id = item.get("msg_id")
    if not isinstance(text, str) or not (text := clean(text)):
        return None
    return (msg_id if isinstance(msg_id, int) else None), text


def file_info(proxy: MsgProxy) -> tuple[int | None, bool, int | None]:
    if proxy.content_type not in FILE_TYPES:
        return None, False, None
    doc = proxy.get_doc(proxy.msg)
    local = doc.get("local") or {}
    return doc.get("id"), bool(local.get("is_downloading_completed")), doc.get("size")


def msg_payload(proxy: MsgProxy, model: Model) -> dict[str, Any]:
    file_id, downloaded, _ = file_info(proxy)
    content_type = proxy.content_type or "unknown"
    duration = None
    if content_type in ("audio", "voice", "video", "recording"):
        duration = proxy.get_doc(proxy.msg, deep=1).get("duration")
    text = proxy.text_content if proxy.is_text else proxy.caption
    return {
        "id": proxy.msg_id,
        "date": proxy.msg["date"],
        "sender_id": proxy.sender_id,
        "sender": model.users.get_user_label(proxy.sender_id),
        "is_me": model.is_me(proxy.sender_id),
        "type": content_type,
        "text": text or "",
        "duration": duration,
        "file_path": proxy.local_path if file_id and downloaded else None,
        "raw": proxy.msg,
    }


class Hooks:
    def __init__(
        self,
        model: Model,
        download: Download,
        on_change: Callable[[], None],
        hooks: list[dict[str, Any]] | None = None,
    ) -> None:
        self.model = model
        self.download = download
        self.on_change = on_change
        self.hooks = config.HOOKS if hooks is None else hooks
        self.notes: OrderedDict[int, dict[int, list[Note]]] = OrderedDict()
        self.seen: dict[int, tuple] = {}
        self.pending: Job | None = None
        self.requests = 0
        self.proc: subprocess.Popen | None = None
        self.running: int | None = None
        self.cancelled = False
        self.cond = threading.Condition()
        self.max_download_size = utils.parse_size(config.MAX_DOWNLOAD_SIZE)
        if self.hooks:
            threading.Thread(target=self._loop, daemon=True).start()
            atexit.register(self.stop)

    def note(self, chat_id: int) -> list[Note]:
        with self.cond:
            by_hook = self.notes.get(chat_id, {})
            return [note for i in sorted(by_hook) for note in by_hook[i]]

    def request(self, chat: dict[str, Any]) -> None:
        if not self.hooks:
            return
        chat_id = chat["id"]
        with self.cond:
            if self.pending and self.pending[0] != chat_id:
                self.seen.pop(self.pending[0], None)
                self.pending = None
                self.requests += 1
            if self.running not in (None, chat_id) and not self.cancelled:
                self.cancelled = True
                self.seen.pop(self.running, None)
                if proc := self.proc:
                    self._kill(proc)
        ids = self.model.msgs.msg_ids[chat_id][: config.HOOK_MSGS]
        msgs = self.model.msgs.msgs[chat_id]
        proxies = [MsgProxy(msgs[i]) for i in reversed(ids) if i in msgs]
        if not proxies:
            return
        signature = tuple(
            (p.msg_id, p.msg.get("edit_date", 0), file_info(p)[1]) for p in proxies
        )
        if self.seen.get(chat_id) == signature:
            return
        types = {p.content_type for p in proxies}
        matched = [
            i
            for i, hook in enumerate(self.hooks)
            if not hook.get("types") or types & set(hook["types"])
        ]
        self.seen[chat_id] = signature
        with self.cond:
            has_notes = chat_id in self.notes
        if not matched and not has_notes:
            return
        payload = json.dumps(
            {
                "chat": {
                    "id": chat_id,
                    "title": chat.get("title", ""),
                    "type": chat.get("type", {}).get("@type"),
                },
                "me": self.model.get_me().get("id"),
                "msgs": [msg_payload(p, self.model) for p in proxies],
            }
        )
        downloads = self._missing_files(proxies, matched)
        with self.cond:
            self.pending = (chat_id, payload, matched, downloads)
            self.requests += 1
            self.cond.notify()

    def _missing_files(
        self, proxies: list[MsgProxy], matched: list[int]
    ) -> list[tuple[int, int, int]]:
        types = {t for i in matched for t in self.hooks[i].get("types") or ()}
        missing = []
        for proxy in proxies:
            if proxy.content_type not in types:
                continue
            file_id, downloaded, size = file_info(proxy)
            if not file_id or downloaded or self.downloading(file_id):
                continue
            if size and size <= self.max_download_size:
                missing.append((file_id, proxy.chat_id, proxy.msg_id))
        return missing

    def downloading(self, file_id: int) -> bool:
        downloads, streamed = self.model.downloads, self.model.streamed
        return file_id in downloads and file_id not in streamed

    def _loop(self) -> None:
        while True:
            with self.cond:
                while self.pending is None:
                    self.cond.wait()
                while True:
                    requests = self.requests
                    self.cond.wait(DEBOUNCE)
                    if requests == self.requests:
                        break
                job, self.pending = self.pending, None
                if job is None:
                    continue
                self.running, self.cancelled = job[0], False
            try:
                self._process(job)
            except Exception:
                log.exception("Hook job failed")

    def _process(self, job: Job) -> None:
        chat_id, payload, matched, downloads = job
        try:
            for file_id, msg_chat_id, msg_id in downloads:
                if not self.downloading(file_id):
                    self.download(file_id, msg_chat_id, msg_id)
            for i in range(len(self.hooks)):
                if self.cancelled:
                    break
                if i in matched:
                    self._run(chat_id, i, payload)
                else:
                    self._set(chat_id, i, [])
        finally:
            with self.cond:
                self.running = None

    def _run(self, chat_id: int, index: int, payload: str) -> None:
        hook = self.hooks[index]
        args = shlex.split(hook["cmd"])
        args[0] = os.path.expanduser(args[0])
        with tempfile.TemporaryFile() as err:
            try:
                proc = subprocess.Popen(
                    args,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=err,
                    start_new_session=True,
                    encoding="utf-8",
                    errors="replace",
                )
            except OSError:
                log.exception("Can't start hook: %s", hook["cmd"])
                return
            with self.cond:
                self.proc = proc
                if self.cancelled:
                    self._kill(proc)
            timeout = hook.get("timeout", DEFAULT_TIMEOUT)
            timer = threading.Timer(timeout, self._kill, [proc])
            timer.start()
            try:
                assert proc.stdin and proc.stdout
                try:
                    proc.stdin.write(payload)
                    proc.stdin.close()
                except BrokenPipeError:
                    pass
                notes: list[Note] = []
                for line in proc.stdout:
                    if (note := parse_line(line)) is not None:
                        notes.append(note)
                        self._set(chat_id, index, self._merge(chat_id, index, notes))
                code = proc.wait()
            finally:
                if proc.stdout:
                    proc.stdout.close()
                timer.cancel()
                self.proc = None
            if code != 0 and self.cancelled:
                log.info("Hook %s cancelled", hook["cmd"])
                return
            if code != 0:
                err.seek(0)
                tail = err.read()[-2000:].decode(errors="replace")
                log.error("Hook %s exited with %s: %s", hook["cmd"], code, tail)
                return
            self._set(chat_id, index, notes)

    def _merge(self, chat_id: int, index: int, notes: list[Note]) -> list[Note]:
        with self.cond:
            old = self.notes.get(chat_id, {}).get(index, [])
        done = {msg_id for msg_id, _ in notes}
        return notes + [note for note in old if note[0] not in done]

    def _set(self, chat_id: int, index: int, notes: list[Note]) -> None:
        with self.cond:
            by_hook = self.notes.get(chat_id, {})
            if by_hook.get(index, []) == notes:
                return
            if notes:
                by_hook[index] = notes
            else:
                by_hook.pop(index, None)
            if by_hook:
                self.notes[chat_id] = by_hook
                self.notes.move_to_end(chat_id)
                while len(self.notes) > MAX_CHATS:
                    evicted, _ = self.notes.popitem(last=False)
                    self.seen.pop(evicted, None)
            else:
                self.notes.pop(chat_id, None)
        self.on_change()

    def add_notes(self, chat_id: int, notes: list[Note]) -> None:
        self._set(chat_id, COMMAND_NOTES, self._merge(chat_id, COMMAND_NOTES, notes))

    @staticmethod
    def _kill(proc: subprocess.Popen) -> None:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass

    def stop(self) -> None:
        if proc := self.proc:
            self._kill(proc)
