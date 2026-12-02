import re
from dataclasses import dataclass
from typing import Any

from tg.msg import MsgProxy
from tg.utils import string_len_dwc

CONTROL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]+")

UNSUPPORTED = {
    "inlineKeyboardButtonTypeCallbackWithPassword": "needs your password",
    "inlineKeyboardButtonTypeCallbackGame": "game",
    "inlineKeyboardButtonTypeBuy": "payment",
    "inlineKeyboardButtonTypeUser": "user profile",
    "inlineKeyboardButtonTypeSwitchInline": "inline query",
    "keyboardButtonTypeRequestPhoneNumber": "shares your phone number",
    "keyboardButtonTypeRequestLocation": "shares your location",
    "keyboardButtonTypeRequestPoll": "creates a poll",
    "keyboardButtonTypeRequestUsers": "shares users",
    "keyboardButtonTypeRequestChat": "shares a chat",
}


@dataclass
class Button:
    row: int
    label: str
    kind: str
    value: str
    hint: str


def clean(text: str) -> str:
    return CONTROL_RE.sub(" ", text).strip()


def _button(row: int, item: dict[str, Any]) -> Button | None:
    label = clean(item.get("text") or "")
    if not label:
        return None
    btype = item.get("type") or {}
    kind = btype.get("@type", "")
    if kind == "inlineKeyboardButtonTypeCallback":
        return Button(row, label, "callback", btype.get("data", ""), "bot action")
    if kind == "inlineKeyboardButtonTypeCopyText":
        text = btype.get("text", "")
        return Button(row, label, "copy", text, f"copy {clean(text)}")
    if kind == "keyboardButtonTypeText":
        return Button(row, label, "send", item["text"], f"send «{label}»")
    if url := btype.get("url"):
        web = kind.endswith("WebApp")
        hint = f"web app, {clean(url)}" if web else clean(url)
        return Button(row, label, "url", url, hint)
    reason = UNSUPPORTED.get(kind, kind or "unknown")
    return Button(row, label, "unsupported", "", f"{reason}, not supported")


def msg_buttons(msg: MsgProxy) -> list[Button]:
    markup = msg.reply_markup or {}
    buttons = []
    for row, items in enumerate(markup.get("rows") or []):
        for item in items:
            if button := _button(row, item):
                buttons.append(button)
    return buttons


def picker_rows(buttons: list[Button]) -> str:
    width = max((string_len_dwc(b.label) for b in buttons), default=0)
    digits = len(str(len(buttons)))
    return "\n".join(
        f"{i}\t\x1b[1m{i + 1:<{digits}}\x1b[0m  "
        f"{b.label}{' ' * (width - string_len_dwc(b.label))}"
        f"\t\x1b[2m· {b.hint}\x1b[0m"
        for i, b in enumerate(buttons)
    )
