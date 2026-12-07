import json
import logging
import os
import signal
import subprocess
from tempfile import TemporaryFile
from typing import Any

from tg.hooks import clean, msg_payload
from tg.models import Model
from tg.msg import MsgProxy

log = logging.getLogger(__name__)

HISTORY = 50
DEFAULT_TIMEOUT = 300
MAX_TIMEOUT = 7 * 24 * 3600

Action = tuple[str, int | None, str]


def spec_name(spec: Any) -> str | None:
    if not isinstance(spec, dict):
        return None
    name, cmd = spec.get("name"), spec.get("cmd")
    if not isinstance(name, str) or not isinstance(cmd, str):
        return None
    name = "_".join(name.split())
    return name if name and cmd.strip() else None


def payload(model: Model, chat: dict[str, Any]) -> dict[str, Any] | None:
    chat_id = chat["id"]
    with model.msgs.lock:
        ids = list(model.msgs.msg_ids[chat_id])
        msgs = dict(model.msgs.msgs[chat_id])
        index = model.msgs.current_msgs[chat_id]
    if not ids or index >= len(ids) or ids[index] not in msgs:
        return None
    current = MsgProxy(msgs[ids[index]])
    picked = [i for i in model.selected.get(chat_id, []) if i in msgs]
    selected = [MsgProxy(msgs[i]) for i in sorted(picked)] or [current]
    recent = [MsgProxy(msgs[i]) for i in reversed(ids[:HISTORY]) if i in msgs]
    return {
        "chat": {
            "id": chat_id,
            "title": chat.get("title", ""),
            "type": chat.get("type", {}).get("@type"),
        },
        "me": model.get_me().get("id"),
        "msg": msg_payload(current, model),
        "selected": [msg_payload(p, model) for p in selected],
        "msgs": [msg_payload(p, model) for p in recent],
    }


def env(data: dict[str, Any]) -> dict[str, str]:
    msg = data["msg"]
    return {
        **os.environ,
        "TG_CHAT_ID": str(data["chat"]["id"]),
        "TG_CHAT_TITLE": data["chat"]["title"],
        "TG_MSG_ID": str(msg["id"]),
        "TG_MSG_TEXT": msg["text"],
    }


def run(spec: dict[str, Any], stdin: str, env: dict[str, str]) -> tuple[int, str, str]:
    timeout = spec.get("timeout")
    if not isinstance(timeout, (int, float)) or isinstance(timeout, bool):
        timeout = DEFAULT_TIMEOUT
    timeout = min(max(timeout, 0.1), MAX_TIMEOUT)
    with TemporaryFile() as src, TemporaryFile() as out, TemporaryFile() as err:
        src.write(stdin.encode())
        src.seek(0)
        proc = subprocess.Popen(
            spec["cmd"],
            shell=True,
            stdin=src,
            stdout=out,
            stderr=err,
            env=env,
            start_new_session=True,
        )
        try:
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                pass
            proc.wait()
            raise
        out.seek(0)
        err.seek(0)
        return (
            proc.returncode,
            out.read().decode("utf-8", "replace"),
            err.read().decode("utf-8", "replace"),
        )


def parse_action(line: str) -> Action | None:
    line = line.strip()
    if not line:
        return None
    try:
        item = json.loads(line)
    except ValueError:
        return "info", None, clean(line)
    if not isinstance(item, dict):
        return "info", None, clean(line)
    kind, text, msg_id = item.get("type"), item.get("text"), item.get("msg_id")
    if kind not in ("info", "error", "note") or not isinstance(text, str):
        log.warning("Command printed an unknown action: %.200s", line)
        return None
    if not (text := clean(text)):
        return None
    return kind, msg_id if isinstance(msg_id, int) else None, text
