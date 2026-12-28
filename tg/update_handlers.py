import logging
from collections.abc import Callable
from functools import wraps
from typing import Any

from tg import config, utils
from tg.controllers import Controller
from tg.models import is_main_list, main_list_order
from tg.msg import MsgProxy
from tg.tdlib import error_message

log = logging.getLogger(__name__)

UpdateHandler = Callable[[Controller, dict[str, Any]], None]

handlers: dict[str, UpdateHandler] = {}

max_download_size: int = utils.parse_size(config.MAX_DOWNLOAD_SIZE)


def update_handler(
    update_type: str,
) -> Callable[[UpdateHandler], UpdateHandler]:
    def decorator(fun: UpdateHandler) -> UpdateHandler:
        assert update_type not in handlers, (
            f"Update type <{update_type}> already has handler: {handlers[update_type]}"
        )

        @wraps(fun)
        def wrapper(controller: Controller, update: dict[str, Any]) -> None:
            try:
                fun(controller, update)
            except Exception:
                log.exception("Error happened in handler: %s", update_type)

        handlers[update_type] = wrapper
        return wrapper

    return decorator


@update_handler("updateMessageContent")
def update_message_content(controller: Controller, update: dict[str, Any]) -> None:
    chat_id = update["chat_id"]
    message_id = update["message_id"]
    controller.model.msgs.update_msg(chat_id, message_id, content=update["new_content"])
    pinned = controller.model.pinned.get(chat_id)
    if pinned and pinned["id"] == message_id:
        pinned["content"] = update["new_content"]

    current_chat_id = controller.model.current_chat_id
    if current_chat_id == chat_id:
        controller.render_msgs()


@update_handler("updateMessageInteractionInfo")
def update_message_interaction_info(
    controller: Controller, update: dict[str, Any]
) -> None:
    chat_id = update["chat_id"]
    message_id = update["message_id"]
    info = update.get("interaction_info") or {}
    controller.model.msgs.update_msg(chat_id, message_id, interaction_info=info)

    if controller.model.current_chat_id == chat_id:
        controller.render_msgs()


@update_handler("updateMessageUnreadReactions")
def update_message_unread_reactions(
    controller: Controller, update: dict[str, Any]
) -> None:
    chat_id = update["chat_id"]
    message_id = update["message_id"]
    reactions = update.get("unread_reactions") or []
    count = update["unread_reaction_count"]

    current_chat_id = controller.model.current_chat_id
    if controller.model.chats.update_chat(chat_id, unread_reaction_count=count):
        controller.refresh_current_chat(current_chat_id, chat_id)
    controller.notify_for_reactions(chat_id, message_id, reactions)


@update_handler("updateChatUnreadReactionCount")
def update_chat_unread_reaction_count(
    controller: Controller, update: dict[str, Any]
) -> None:
    chat_id = update["chat_id"]
    count = update["unread_reaction_count"]
    if not count:
        controller.forget_reactions(chat_id)

    current_chat_id = controller.model.current_chat_id
    if controller.model.chats.update_chat(chat_id, unread_reaction_count=count):
        controller.refresh_current_chat(current_chat_id, chat_id)


@update_handler("updateMessageEdited")
def update_message_edited(controller: Controller, update: dict[str, Any]) -> None:
    chat_id = update["chat_id"]
    message_id = update["message_id"]
    controller.model.msgs.update_msg(
        chat_id,
        message_id,
        edit_date=update["edit_date"],
        reply_markup=update.get("reply_markup"),
    )

    current_chat_id = controller.model.current_chat_id
    if current_chat_id == chat_id:
        controller.render_msgs()


@update_handler("updateNewMessage")
def update_new_message(controller: Controller, update: dict[str, Any]) -> None:
    msg = MsgProxy(update["message"])
    if msg.msg["content"]["@type"] == "messagePinMessage":
        controller.model.forget_pinned(msg.chat_id)
    controller.model.add_new_msg(msg.chat_id, msg.msg)
    current_chat_id = controller.model.current_chat_id
    if current_chat_id == msg.chat_id:
        controller.render_msgs()
    if msg.file_id and msg.size and msg.size <= max_download_size:
        controller.download(msg.file_id, msg.chat_id, msg["id"])

    controller.notify_for_message(msg.chat_id, msg)


@update_handler("updateChatPosition")
def update_chat_position(controller: Controller, update: dict[str, Any]) -> None:
    current_chat_id = controller.model.current_chat_id
    chat_id = update["chat_id"]
    position = update["position"]
    if not is_main_list(position):
        return  # archive / folder positions don't affect the main list
    info = {"order": position["order"], "is_pinned": position.get("is_pinned", False)}
    if controller.model.chats.update_chat(chat_id, **info):
        controller.refresh_current_chat(current_chat_id, chat_id)


@update_handler("updateChatTitle")
def update_chat_title(controller: Controller, update: dict[str, Any]) -> None:
    chat_id = update["chat_id"]
    title = update["title"]

    current_chat_id = controller.model.current_chat_id
    if controller.model.chats.update_chat(chat_id, title=title):
        controller.refresh_current_chat(current_chat_id, chat_id)


@update_handler("updateChatPhoto")
def update_chat_photo(controller: Controller, update: dict[str, Any]) -> None:
    controller.model.chats.update_chat(update["chat_id"], photo=update.get("photo"))


@update_handler("updateUnreadChatCount")
def update_unread_chat_count(controller: Controller, update: dict[str, Any]) -> None:
    if update["chat_list"].get("@type") == "chatListMain":
        controller.render_chats()


@update_handler("updateChatIsMarkedAsUnread")
def update_chat_is_marked_as_unread(
    controller: Controller, update: dict[str, Any]
) -> None:
    chat_id = update["chat_id"]
    is_marked_as_unread = update["is_marked_as_unread"]

    current_chat_id = controller.model.current_chat_id
    if controller.model.chats.update_chat(
        chat_id, is_marked_as_unread=is_marked_as_unread
    ):
        controller.refresh_current_chat(current_chat_id, chat_id)


@update_handler("updateNewChat")
def update_new_chat(controller: Controller, update: dict[str, Any]) -> None:
    chat = update["chat"]
    controller.model.chats.add_chat(chat)


@update_handler("updateChatReadOutbox")
def update_chat_read_outbox(controller: Controller, update: dict[str, Any]) -> None:
    chat_id = update["chat_id"]
    last_read_outbox_message_id = update["last_read_outbox_message_id"]

    current_chat_id = controller.model.current_chat_id
    if controller.model.chats.update_chat(
        chat_id, last_read_outbox_message_id=last_read_outbox_message_id
    ):
        controller.refresh_current_chat(current_chat_id, chat_id)


@update_handler("updateChatReadInbox")
def update_chat_read_inbox(controller: Controller, update: dict[str, Any]) -> None:
    chat_id = update["chat_id"]
    last_read_inbox_message_id = update["last_read_inbox_message_id"]
    unread_count = update["unread_count"]

    current_chat_id = controller.model.current_chat_id
    if controller.model.chats.update_chat(
        chat_id,
        last_read_inbox_message_id=last_read_inbox_message_id,
        unread_count=unread_count,
    ):
        controller.refresh_current_chat(current_chat_id, chat_id)


@update_handler("updateChatDraftMessage")
def update_chat_draft_message(controller: Controller, update: dict[str, Any]) -> None:
    chat_id = update["chat_id"]
    # FIXME: ignoring draft message itself for now because UI can't show it
    # draft_message = update["draft_message"]
    order = main_list_order(update.get("positions", []))

    current_chat_id = controller.model.current_chat_id
    if controller.model.chats.update_chat(chat_id, order=order):
        controller.refresh_current_chat(current_chat_id, chat_id)


@update_handler("updateChatLastMessage")
def update_chat_last_message(controller: Controller, update: dict[str, Any]) -> None:
    chat_id = update["chat_id"]
    last_message = update.get("last_message")
    if not last_message:
        # according to documentation it can be null
        log.warning("last_message is null: %s", update)
        return

    info = {}
    info["last_message"] = last_message
    if any(is_main_list(p) for p in update.get("positions", [])):
        info["order"] = main_list_order(update["positions"])

    current_chat_id = controller.model.current_chat_id
    if controller.model.chats.update_chat(chat_id, **info):
        controller.refresh_current_chat(current_chat_id, chat_id)


@update_handler("updateScopeNotificationSettings")
def update_scope_notification_settings(
    controller: Controller, update: dict[str, Any]
) -> None:
    scope = update["scope"]["@type"]
    muted = update["notification_settings"].get("mute_for", 0) > 0
    controller.model.chats.scopes_muted[scope] = muted
    controller.render()


@update_handler("updateChatNotificationSettings")
def update_chat_notification_settings(
    controller: Controller, update: dict[str, Any]
) -> None:
    chat_id = update["chat_id"]
    notification_settings = update["notification_settings"]
    if controller.model.chats.update_chat(
        chat_id, notification_settings=notification_settings
    ):
        controller.render_chat(chat_id)


@update_handler("updateMessageSendSucceeded")
def update_message_send_succeeded(
    controller: Controller, update: dict[str, Any]
) -> None:
    chat_id = update["message"]["chat_id"]
    msg_id = update["old_message_id"]
    controller.model.add_new_msg(chat_id, update["message"])
    controller.model.msgs.remove_messages(chat_id, [msg_id])

    current_chat_id = controller.model.current_chat_id
    if current_chat_id == chat_id:
        controller.render_msgs()


@update_handler("updateMessageSendFailed")
def update_message_send_failed(controller: Controller, update: dict[str, Any]) -> None:
    update_message_send_succeeded(controller, update)
    controller.present_sent(error_message(update.get("error")))


@update_handler("updateFile")
def update_file(controller: Controller, update: dict[str, Any]) -> None:
    controller.stream.update(update["file"])
    file_id = update["file"]["id"]
    local = update["file"]["local"]
    if local.get("is_downloading_completed"):
        controller.limit_cache()
    chat_id, msg_id = controller.model.downloads.get(file_id, (None, None))
    if chat_id is None or msg_id is None:
        if not local.get("path") and not local.get("is_downloading_completed"):
            forget_file(controller, file_id, local)
        return
    msg = controller.model.msgs.msgs.get(chat_id, {}).get(msg_id)
    if not msg:
        if local.get("is_downloading_completed"):
            controller.model.downloads.pop(file_id, None)
        return
    proxy = MsgProxy(msg)
    proxy.local = local
    controller.render_msgs_of(chat_id)
    if proxy.is_downloaded:
        controller.model.downloads.pop(file_id)
        controller.model.streamed.discard(file_id)


@update_handler("updateMessageContentOpened")
def update_message_content_opened(
    controller: Controller, update: dict[str, Any]
) -> None:
    chat_id = update["chat_id"]
    message_id = update["message_id"]
    controller.model.msgs.update_msg_content_opened(chat_id, message_id)
    controller.render_msgs_of(chat_id)


@update_handler("updateDeleteMessages")
def update_delete_messages(controller: Controller, update: dict[str, Any]) -> None:
    if not update["is_permanent"]:
        if update.get("from_cache"):
            controller.model.on_unloaded(update["chat_id"], update["message_ids"])
        return
    chat_id = update["chat_id"]
    msg_ids = update["message_ids"]
    controller.model.msgs.remove_messages(chat_id, msg_ids)
    for msg_id in msg_ids:
        controller.model.forget_pinned(chat_id, msg_id)
    controller.render_msgs_of(chat_id)


@update_handler("updateMessageIsPinned")
def update_message_is_pinned(controller: Controller, update: dict[str, Any]) -> None:
    chat_id = update["chat_id"]
    controller.model.forget_pinned(chat_id)
    controller.model.msgs.update_msg(
        chat_id, update["message_id"], is_pinned=update["is_pinned"]
    )
    controller.render_msgs_of(chat_id)


@update_handler("updateConnectionState")
def update_connection_state(controller: Controller, update: dict[str, Any]) -> None:
    state = update["state"]["@type"]
    states = {
        "connectionStateWaitingForNetwork": "Waiting for network...",
        "connectionStateConnectingToProxy": "Connecting to proxy...",
        "connectionStateConnecting": "Connecting...",
        "connectionStateUpdating": "Updating...",
        # state exists, but when it's "Ready" we want to show "Chats"
        # "connectionStateReady": "Ready",
    }
    controller.model.chats.title = states.get(state, "Chats")
    controller.render_chats()


@update_handler("updateUser")
def update_user(controller: Controller, update: dict[str, Any]) -> None:
    user = update["user"]
    controller.model.users.update_user(user)
    controller.render_chat(user["id"])


@update_handler("updateUserStatus")
def update_user_status(controller: Controller, update: dict[str, Any]) -> None:
    controller.model.users.set_status(update["user_id"], update["status"])
    controller.render_chat(update["user_id"])


@update_handler("updateBasicGroup")
def update_basic_group(controller: Controller, update: dict[str, Any]) -> None:
    basic_group = update["basic_group"]
    controller.model.users.groups[basic_group["id"]] = basic_group
    render_if_current_group(controller, "basic_group_id", basic_group["id"])


@update_handler("updateSupergroup")
def update_supergroup(controller: Controller, update: dict[str, Any]) -> None:
    supergroup = update["supergroup"]
    controller.model.users.supergroups[supergroup["id"]] = supergroup
    render_if_current_group(controller, "supergroup_id", supergroup["id"])


def render_if_current_group(controller: Controller, key: str, group_id: int) -> None:
    chats = controller.model.chats.chats
    index = controller.model.current_chat
    if index < len(chats) and chats[index]["type"].get(key) == group_id:
        controller.render_msgs()


@update_handler("updateChatAction")
def update_user_chat_action(controller: Controller, update: dict[str, Any]) -> None:
    chat_id = update["chat_id"]
    if update["action"]["@type"] == "chatActionCancel":
        controller.model.users.actions.pop(chat_id, None)
    else:
        controller.model.users.actions[chat_id] = update
    controller.render_chat(chat_id)


def forget_file(controller: Controller, file_id: int, local: dict[str, Any]) -> None:
    model = controller.model.msgs
    with model.lock:
        chats = [(chat_id, list(msgs.values())) for chat_id, msgs in model.msgs.items()]
    for chat_id, msgs in chats:
        stale = [proxy for proxy in map(MsgProxy, msgs) if has_file(proxy, file_id)]
        for proxy in stale:
            proxy.local = local
        if stale:
            controller.render_msgs_of(chat_id)


def has_file(proxy: MsgProxy, file_id: int) -> bool:
    try:
        return proxy.file_id == file_id and proxy.is_downloaded
    except (KeyError, IndexError, TypeError):
        return False
