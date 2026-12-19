import asyncio
import functools
import logging
from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping, Sequence
from enum import Enum
from http import HTTPStatus
from typing import TYPE_CHECKING, Any, Unpack, overload, override

import msgspec

from bostie._util import decode_answer, split_subcommands
from bostie.enums import (
    ApplicationIntegrationType,
    CommandType,
    InteractionCallbackType,
    JSONErrorCode,
    Locale,
    MessageFlags,
)
from bostie.errors import (
    HTTPException,
    InteractionExpired,
    InteractionNotAnswered,
    InteractionResponded,
    StateError,
)
from bostie.file import File
from bostie.models import (
    AllowedMentions,
    Attachment,
    AutocompleteInteraction,
    CommandData,
    CommandInteraction,
    ComponentData,
    ComponentInteraction,
    EditParts,
    EntitySelectData,
    Member,
    Message,
    MessageParts,
    ModalSubmitInteraction,
    PartialChannel,
    PartialMessage,
    ResolvedMember,
    Role,
    StringSelectData,
    SubmittedCheckbox,
    SubmittedColorPicker,
    SubmittedFileUpload,
    SubmittedIds,
    SubmittedInput,
    SubmittedLabel,
    SubmittedRadioGroup,
    SubmittedTextInput,
    SubmittedValues,
    User,
    WebhookMessage,
    decode,
    decode_message,
)
from bostie.models.base import check_keys, decoder
from bostie.models.message import _in_guild, _message_body
from bostie.rest.messages import _delete_later
from bostie.ui import ModalDict
from bostie.voice.connection import ContextVoice

if TYPE_CHECKING:
    from bostie.bot import Bot
    from bostie.rest.channels import Typing

_log = logging.getLogger("bostie.context")

_TOKEN_LIFETIME = 15 * 60
_CALLBACK_ROUTE = "/interactions/{interaction_id}/{interaction_token}/callback"
_ORIGINAL_ROUTE = "/webhooks/{application_id}/{interaction_token}/messages/@original"
_FOLLOWUP_ROUTE = "/webhooks/{application_id}/{interaction_token}"
_MESSAGE_ROUTE = "/webhooks/{application_id}/{interaction_token}/messages/{message_id}"
_USER_INSTALL_FOLLOWUPS = 5


class _ResponseState(Enum):
    PENDING = "pending"
    DEFERRED = "deferred"
    DEFERRED_UPDATE = "deferred_update"
    RESPONDED = "responded"
    MODAL = "modal"
    EXPIRED = "expired"


class _CallbackResource(msgspec.Struct):
    message: msgspec.Raw


class _CallbackResponse(msgspec.Struct):
    resource: _CallbackResource


class _ActivityInstance(msgspec.Struct):
    id: str


class _LaunchResource(msgspec.Struct):
    activity_instance: _ActivityInstance


class _LaunchResponse(msgspec.Struct):
    resource: _LaunchResource


class ReplyParts(MessageParts, total=False):
    """The parts of an answer; without `ephemeral`, the command's setting applies."""

    ephemeral: bool


class ReplyEditParts(EditParts, total=False):
    """The parts of an edit; `ephemeral` cannot change a sent message and only warns."""

    ephemeral: bool


type _AnyReplyParts = ReplyParts | ReplyEditParts

_REPLY_PARTS = ReplyParts.__optional_keys__
_REPLY_EDIT_PARTS = ReplyEditParts.__optional_keys__


class _InteractionContext[
    I: CommandInteraction
    | ComponentInteraction
    | ModalSubmitInteraction
    | AutocompleteInteraction
]:
    def __init__(self, interaction: I, bot: "Bot", *, received: float) -> None:
        self.interaction = interaction
        self.bot = bot
        self._received = received
        self._state = _ResponseState.PENDING
        self._lock = asyncio.Lock()
        self._loop = asyncio.get_running_loop()

    @property
    def user(self) -> User:
        """The user who triggered the interaction, in a guild or in a DM."""
        return self.interaction.user

    @property
    def member(self) -> Member | None:
        return self.interaction.member

    @property
    def guild_id(self) -> int | None:
        return self.interaction.guild_id

    @property
    def channel_id(self) -> int | None:
        return self.interaction.channel_id

    @property
    def channel(self) -> PartialChannel | None:
        return self.interaction.channel

    @property
    def locale(self) -> Locale:
        return self.interaction.locale

    @property
    def voice(self) -> ContextVoice:
        """Voice in this guild; `connect()` joins the channel of the user who ran it."""
        return ContextVoice(self.bot.voice, self.guild_id, self.user.id)

    def _ensure_alive(self) -> None:
        if self._state is _ResponseState.EXPIRED:
            raise InteractionExpired("Discord no longer accepts this interaction")
        if self._loop.time() - self._received > _TOKEN_LIFETIME:
            raise InteractionExpired(
                "interactions can only be answered within 15 minutes"
            )
        if self._state is _ResponseState.MODAL:
            raise InteractionResponded(
                "the interaction was answered with a modal; answer its submit instead"
            )

    async def _callback(
        self,
        type: InteractionCallbackType,
        data: Mapping[str, Any] | None = None,
        files: Sequence[File] = (),
    ) -> bytes:
        body: dict[str, Any] = {"type": type}
        if data is not None:
            body["data"] = data
        return await self._send(
            "POST",
            _CALLBACK_ROUTE,
            json=body,
            files=files,
            query={"with_response": True},
            interaction_id=self.interaction.id,
            interaction_token=self.interaction.token,
        )

    async def _webhook(
        self,
        method: str,
        route: str,
        body: Mapping[str, Any] | None = None,
        files: Sequence[File] = (),
        **ids: int,
    ) -> bytes:
        return await self._send(
            method,
            route,
            json=body,
            files=files,
            application_id=self.interaction.application_id,
            interaction_token=self.interaction.token,
            **ids,
        )

    async def _send(self, method: str, route: str, **request: Any) -> bytes:
        try:
            response = await self.bot.http.send(method, route, **request)
        except HTTPException as error:
            if error.status == HTTPStatus.UNAUTHORIZED or (
                error.status == HTTPStatus.NOT_FOUND
                and error.code
                in (JSONErrorCode.UNKNOWN_WEBHOOK, JSONErrorCode.UNKNOWN_INTERACTION)
            ):
                self._state = _ResponseState.EXPIRED
            raise
        return response


class _ReplyingContext[
    I: CommandInteraction | ComponentInteraction | ModalSubmitInteraction,
    M: Message | WebhookMessage,
](_InteractionContext[I], ABC):
    _original_ephemeral = False
    _warned_ephemeral = False
    _followups = 0

    def __init__(
        self,
        interaction: I,
        bot: "Bot",
        *,
        received: float,
        ephemeral: bool,
        allowed_mentions: AllowedMentions,
        deletions: set[asyncio.Task[None]],
    ) -> None:
        super().__init__(interaction, bot, received=received)
        self._ephemeral = ephemeral
        self._allowed_mentions = allowed_mentions
        self._deletions = deletions

    def typing(self) -> "Typing":
        """Typing in the interaction's channel, awaited once or kept in `async with`."""
        if self.channel_id is None:
            raise StateError("this interaction has no channel to type in")
        return self.bot.rest.channels.trigger_typing_indicator(self.channel_id)

    async def respond(
        self,
        content: str | None = None,
        *,
        delete_after: float | None = None,
        **parts: Unpack[ReplyParts],
    ) -> WebhookMessage:
        """Answer, fill in the deferred answer, or send a follow-up, whichever fits.

        `delete_after` deletes that message so many seconds later, within 15 minutes.
        """
        body, files = self._message_body(content, _REPLY_PARTS, parts)
        async with self._lock:
            self._ensure_alive()
            match self._state:
                case _ResponseState.PENDING:
                    response = await self._respond_with_callback(body, files, parts)
                    decode, original = _from_callback(_webhook_message), True
                case _ResponseState.DEFERRED:
                    response = await self._edit_original(body, files, parts)
                    decode, original = _webhook_message, True
                case _:
                    response = await self._send_followup(body, files, parts)
                    decode, original = _webhook_message, False
            self._state = _ResponseState.RESPONDED
            message = self._answer(decode, response)
        self._delete_later(delete_after, None if original else message.id)
        return message

    async def defer(self, *, ephemeral: bool | None = None) -> None:
        """Show "thinking…" and answer later with `respond`."""
        async with self._lock:
            self._ensure_alive()
            if self._state is _ResponseState.RESPONDED:
                raise InteractionResponded("the interaction was already answered")
            if self._state is _ResponseState.PENDING:
                await self._defer(
                    ephemeral=self._ephemeral if ephemeral is None else ephemeral
                )

    @overload
    async def edit(self, /, **parts: Unpack[ReplyEditParts]) -> M: ...

    @overload
    async def edit(
        self, message_id: int, /, **parts: Unpack[ReplyEditParts]
    ) -> WebhookMessage: ...

    async def edit(
        self, message_id: int | None = None, /, **parts: Unpack[ReplyEditParts]
    ) -> M | WebhookMessage:
        """Edit the original answer, or the follow-up `message_id`.

        A part not given stays and None clears it. With `files` or `attachments`,
        only the listed `attachments` stay.
        """
        body, files = self._message_body(None, _REPLY_EDIT_PARTS, parts)
        async with self._lock:
            self._ensure_alive()
            self._ensure_answered("edit")
            if message_id is not None:
                response = await self._webhook(
                    "PATCH", _MESSAGE_ROUTE, body, files, message_id=message_id
                )
                return self._answer(_webhook_message, response)
            response = await self._edit_original(body, files, parts)
            self._finish_deferred()
            return self._answer(self._decode_original, response)

    @overload
    async def fetch(self, /) -> M: ...

    @overload
    async def fetch(self, message_id: int, /) -> WebhookMessage: ...

    async def fetch(self, message_id: int | None = None, /) -> M | WebhookMessage:
        """The original answer as Discord has it now, or the follow-up `message_id`."""
        async with self._lock:
            self._ensure_alive()
            self._ensure_answered("fetch the answer of")
            if message_id is not None:
                response = await self._webhook(
                    "GET", _MESSAGE_ROUTE, message_id=message_id
                )
                return self._answer(_webhook_message, response)
            response = await self._webhook("GET", _ORIGINAL_ROUTE)
            return self._answer(self._decode_original, response)

    async def followup(
        self,
        content: str | None = None,
        *,
        delete_after: float | None = None,
        **parts: Unpack[ReplyParts],
    ) -> WebhookMessage:
        """Send another message, or fill in the answer right after `defer()`."""
        body, files = self._message_body(content, _REPLY_PARTS, parts)
        async with self._lock:
            self._ensure_alive()
            self._ensure_answered("send a follow-up to")
            original = self._state is _ResponseState.DEFERRED
            if original:
                response = await self._edit_original(body, files, parts)
            else:
                response = await self._send_followup(body, files, parts)
            self._finish_deferred()
            message = self._answer(_webhook_message, response)
        self._delete_later(delete_after, None if original else message.id)
        return message

    async def delete(self, message_id: int | None = None, /) -> None:
        """Delete the original answer, or the follow-up `message_id`."""
        async with self._lock:
            self._ensure_alive()
            self._ensure_answered("delete the answer of")
            if message_id is not None:
                await self._webhook("DELETE", _MESSAGE_ROUTE, message_id=message_id)
                return
            await self._webhook("DELETE", _ORIGINAL_ROUTE)
            self._finish_deferred()

    async def launch_activity(self) -> str:
        """Open the app's Activity for the user; return the id of its instance."""
        async with self._lock:
            self._ensure_alive()
            if self._state is not _ResponseState.PENDING:
                raise InteractionResponded(
                    "an Activity launch must be the first answer"
                )
            response = await self._callback(InteractionCallbackType.LAUNCH_ACTIVITY)
            self._state = _ResponseState.RESPONDED
        launched: _LaunchResponse = decode_answer(
            decoder(_LaunchResponse).decode, response, took_effect=True
        )
        return launched.resource.activity_instance.id

    async def _open_modal(self, modal: ModalDict) -> None:
        async with self._lock:
            self._ensure_alive()
            if self._state is not _ResponseState.PENDING:
                raise InteractionResponded("a modal can only be the first answer")
            await self._callback(InteractionCallbackType.MODAL, modal)
            self._state = _ResponseState.MODAL

    def _delete_later(self, delay: float | None, message_id: int | None) -> None:
        if delay is not None:
            _delete_later(
                self._deletions, delay, functools.partial(self.delete, message_id)
            )

    def _ensure_answered(self, action: str) -> None:
        if self._state is _ResponseState.PENDING:
            raise InteractionNotAnswered(
                f"cannot {action} an interaction that was not answered yet"
            )

    def _finish_deferred(self) -> None:
        if self._state is _ResponseState.DEFERRED:
            self._state = _ResponseState.RESPONDED

    async def _defer(self, *, ephemeral: bool) -> None:
        await self._callback(
            InteractionCallbackType.DEFERRED_CHANNEL_MESSAGE_WITH_SOURCE,
            {"flags": MessageFlags.EPHEMERAL} if ephemeral else None,
        )
        self._state = _ResponseState.DEFERRED
        self._original_ephemeral = ephemeral

    async def _respond_with_callback(
        self, body: dict[str, Any], files: Sequence[File], parts: ReplyParts
    ) -> bytes:
        flagged = parts.get("ephemeral", self._ephemeral)
        response = await self._callback(
            InteractionCallbackType.CHANNEL_MESSAGE_WITH_SOURCE,
            _with_ephemeral(body, ephemeral=flagged),
            files,
        )
        self._original_ephemeral = flagged
        return response

    async def _send_followup(
        self, body: dict[str, Any], files: Sequence[File], parts: ReplyParts
    ) -> bytes:
        self._followups += 1
        owners = self.interaction.authorizing_integration_owners
        if self._followups == _USER_INSTALL_FOLLOWUPS + 1 and owners.keys() == {
            ApplicationIntegrationType.USER_INSTALL
        }:
            _log.warning(
                "%s: Discord allows 5 follow-ups to an interaction of an app "
                "installed only to the user",
                self._label,
            )
        flagged = parts.get("ephemeral", self._ephemeral)
        return await self._webhook(
            "POST", _FOLLOWUP_ROUTE, _with_ephemeral(body, ephemeral=flagged), files
        )

    async def _edit_original(
        self, body: dict[str, Any], files: Sequence[File], parts: _AnyReplyParts
    ) -> bytes:
        self._warn_if_ephemeral_differs(parts)
        return await self._webhook("PATCH", _ORIGINAL_ROUTE, body, files)

    def _warn_if_ephemeral_differs(self, parts: _AnyReplyParts) -> None:
        ephemeral = parts.get("ephemeral", self._original_ephemeral)
        if ephemeral == self._original_ephemeral:
            return
        if not self._warned_ephemeral:
            self._warned_ephemeral = True
            _log.warning(
                "%s: ephemeral=%s is ignored because the message being edited is %s",
                self._label,
                ephemeral,
                "ephemeral" if self._original_ephemeral else "public",
            )

    def _message_body(
        self,
        content: str | None,
        allowed: frozenset[str],
        parts: _AnyReplyParts,
    ) -> tuple[dict[str, Any], Sequence[File]]:
        check_keys(parts, allowed, "message parts")
        sent = {name: value for name, value in parts.items() if name != "ephemeral"}
        return _message_body(content, sent, mentions=self._allowed_mentions)

    def _answer[A: PartialMessage](
        self, decode: Callable[[bytes], A], body: bytes
    ) -> A:
        return _in_guild(decode_answer(decode, body, took_effect=True), self.guild_id)

    @abstractmethod
    def _decode_original(self, body: bytes) -> M: ...

    @property
    @abstractmethod
    def _label(self) -> str: ...


class Context(_ReplyingContext[CommandInteraction, WebhookMessage]):
    """The context of a command run: who ran it, where, and how to answer."""

    @property
    def command_name(self) -> str:
        """The invoked command with its subcommands, such as `"role color set"`."""
        return _command_name(self.interaction.data)

    async def modal(self, modal: ModalDict) -> None:
        """Answer with a modal built by `ui.modal`; nothing can answer after it."""
        await self._open_modal(modal)

    @override
    def _decode_original(self, body: bytes) -> WebhookMessage:
        return _webhook_message(body)

    @property
    @override
    def _label(self) -> str:
        if self.interaction.data.type is CommandType.CHAT_INPUT:
            return f"/{self.command_name}"
        return self.command_name


class _UpdatingContext[I: ComponentInteraction | ModalSubmitInteraction](
    _ReplyingContext[I, Message | WebhookMessage]
):
    async def defer_update(self) -> None:
        """Acknowledge silently; edit the component's message later with `update`."""
        async with self._lock:
            self._ensure_alive()
            self._ensure_message()
            if self._state is _ResponseState.RESPONDED:
                raise InteractionResponded("the interaction was already answered")
            if self._state is _ResponseState.PENDING:
                await self._defer_update()

    async def update(self, **parts: Unpack[ReplyEditParts]) -> Message | WebhookMessage:
        """Edit the component's message: a part not given stays and None clears it.

        With `files` or `attachments`, only the listed `attachments` stay.
        """
        body, files = self._message_body(None, _REPLY_EDIT_PARTS, parts)
        async with self._lock:
            self._ensure_alive()
            self._ensure_message()
            match self._state:
                case _ResponseState.PENDING:
                    response = await self._update_with_callback(body, files, parts)
                    self._state = _ResponseState.RESPONDED
                    return self._answer(_from_callback(decode_message), response)
                case _ResponseState.DEFERRED_UPDATE:
                    response = await self._edit_original(body, files, parts)
                case _:
                    raise InteractionResponded(
                        "update() needs an unanswered interaction or defer_update()"
                    )
            self._state = _ResponseState.RESPONDED
            return self._answer(decode_message, response)

    async def _defer_update(self) -> None:
        await self._callback(InteractionCallbackType.DEFERRED_UPDATE_MESSAGE)
        self._state = _ResponseState.DEFERRED_UPDATE
        self._original_ephemeral = self._component_message_is_ephemeral()

    async def _update_with_callback(
        self, body: dict[str, Any], files: Sequence[File], parts: ReplyEditParts
    ) -> bytes:
        self._original_ephemeral = self._component_message_is_ephemeral()
        self._warn_if_ephemeral_differs(parts)
        return await self._callback(InteractionCallbackType.UPDATE_MESSAGE, body, files)

    def _ensure_message(self) -> None:
        if self.interaction.message_flags is None:
            raise InteractionResponded(
                "only a modal opened from a message component can update its message"
            )

    def _component_message_is_ephemeral(self) -> bool:
        flags = self.interaction.message_flags
        return flags is not None and MessageFlags.EPHEMERAL in flags

    @override
    def _decode_original(self, body: bytes) -> Message | WebhookMessage:
        return decode_message(body)


class ComponentContext(_UpdatingContext[ComponentInteraction]):
    """The context of a button or select menu use."""

    @property
    def custom_id(self) -> str:
        return self._decoded.custom_id

    @property
    def values(self) -> tuple[str, ...]:
        """The options picked in a string select."""
        return self._data(StringSelectData).values

    @property
    def ids(self) -> tuple[int, ...]:
        """The ids of the users, roles or channels picked in a select."""
        return self._data(EntitySelectData).values

    @property
    def users(self) -> tuple[User, ...]:
        """The users picked in a user or mentionable select."""
        data = self._data(EntitySelectData)
        return _picked(data.values, data.resolved.users.get)

    @property
    def members(self) -> tuple[ResolvedMember, ...]:
        """The members picked in a user or mentionable select in a guild."""
        data = self._data(EntitySelectData)
        return _picked(data.values, data.resolved.member)

    @property
    def roles(self) -> tuple[Role, ...]:
        """The roles picked in a role or mentionable select."""
        data = self._data(EntitySelectData)
        return _picked(data.values, data.resolved.roles.get)

    @property
    def channels(self) -> tuple[PartialChannel, ...]:
        """The channels picked in a channel select."""
        data = self._data(EntitySelectData)
        return _picked(data.values, data.resolved.channels.get)

    async def modal(self, modal: ModalDict) -> None:
        """Answer with a modal built by `ui.modal`; nothing can answer after it."""
        await self._open_modal(modal)

    @functools.cached_property
    def _decoded(self) -> ComponentData:
        return self.interaction.data

    def _data[D: ComponentData](self, kind: type[D]) -> D:
        data = self._decoded
        if not isinstance(data, kind):
            raise TypeError(
                f"{self.custom_id!r} is a {data.component_type.name}, "
                f"not a {kind.__name__}"
            )
        return data

    @property
    @override
    def _label(self) -> str:
        return f"component {self.custom_id}"


class ModalContext(_UpdatingContext[ModalSubmitInteraction]):
    """The context of a modal submit; `update` edits the message that opened it."""

    @property
    def custom_id(self) -> str:
        return self.interaction.data.custom_id

    def text(self, custom_id: str) -> str:
        """What the user typed in the text input `custom_id`."""
        return self._submitted(custom_id, SubmittedTextInput).value

    def values(self, custom_id: str) -> tuple[str, ...]:
        """The options picked in the string select or checkbox group `custom_id`."""
        return self._submitted(custom_id, SubmittedValues).values

    def ids(self, custom_id: str) -> tuple[int, ...]:
        """The ids of the users, roles, channels or files picked in `custom_id`."""
        return self._submitted(custom_id, SubmittedIds).values

    def users(self, custom_id: str) -> tuple[User, ...]:
        """The users picked in the user or mentionable select `custom_id`."""
        resolved = self.interaction.data.resolved
        return _picked(self.ids(custom_id), resolved.users.get)

    def members(self, custom_id: str) -> tuple[ResolvedMember, ...]:
        """The members picked in the user or mentionable select `custom_id`."""
        resolved = self.interaction.data.resolved
        return _picked(self.ids(custom_id), resolved.member)

    def roles(self, custom_id: str) -> tuple[Role, ...]:
        """The roles picked in the role or mentionable select `custom_id`."""
        resolved = self.interaction.data.resolved
        return _picked(self.ids(custom_id), resolved.roles.get)

    def channels(self, custom_id: str) -> tuple[PartialChannel, ...]:
        """The channels picked in the channel select `custom_id`."""
        resolved = self.interaction.data.resolved
        return _picked(self.ids(custom_id), resolved.channels.get)

    def attachments(self, custom_id: str) -> tuple[Attachment, ...]:
        """The files uploaded with the file upload `custom_id`."""
        uploaded = self._submitted(custom_id, SubmittedFileUpload).values
        return _picked(uploaded, self.interaction.data.resolved.attachments.get)

    def choice(self, custom_id: str) -> str | None:
        """The option picked in the radio group `custom_id`, if any."""
        return self._submitted(custom_id, SubmittedRadioGroup).value

    def checked(self, custom_id: str) -> bool:
        """Whether the checkbox `custom_id` is ticked."""
        return self._submitted(custom_id, SubmittedCheckbox).value

    def color(self, custom_id: str) -> int | None:
        """The RGB color picked in `custom_id`, or None if an optional one is empty."""
        return self._submitted(custom_id, SubmittedColorPicker).value

    def _submitted[S: SubmittedInput](self, custom_id: str, kind: type[S]) -> S:
        for component in self.interaction.data.components:
            answer = (
                component.component
                if isinstance(component, SubmittedLabel)
                else component
            )
            if not isinstance(answer, SubmittedInput) or answer.custom_id != custom_id:
                continue
            if not isinstance(answer, kind):
                raise TypeError(
                    f"{custom_id!r} is a {type(answer).__name__}, not a {kind.__name__}"
                )
            return answer
        raise KeyError(f"the modal {self.custom_id!r} has no input {custom_id!r}")

    @property
    @override
    def _label(self) -> str:
        return f"modal {self.custom_id}"


class AutocompleteContext(_InteractionContext[AutocompleteInteraction]):
    """The context of an autocomplete request; it never defers."""

    @property
    def command_name(self) -> str:
        """The command being filled in, with its subcommands."""
        return _command_name(self.interaction.data)

    @property
    def options(self) -> dict[str, Any]:
        """The options filled so far by name, as the handler gets them if they convert.

        Required ones may be missing, and the focused one is the text typed so far.
        """
        data = self.interaction.data
        _, leaves = split_subcommands(data.options)
        found = self.bot._match_command(data)
        if found is None:
            return {option.name: option.value for option in leaves}
        return found[0]._filled(leaves, data.resolved)

    async def respond(self, choices: list[dict[str, Any]]) -> None:
        """Answer with these Discord choice objects; autocomplete results go here."""
        async with self._lock:
            self._ensure_alive()
            if self._state is not _ResponseState.PENDING:
                raise InteractionResponded("the interaction was already answered")
            await self._callback(
                InteractionCallbackType.APPLICATION_COMMAND_AUTOCOMPLETE_RESULT,
                {"choices": choices},
            )
            self._state = _ResponseState.RESPONDED


type AnyContext = Context | ComponentContext | ModalContext


def _command_name(data: CommandData) -> str:
    names, _ = split_subcommands(data.options)
    return " ".join((data.name, *names))


def _picked[T](ids: tuple[int, ...], find: Callable[[int], T | None]) -> tuple[T, ...]:
    return tuple(found for id in ids if (found := find(id)) is not None)


def _with_ephemeral(body: dict[str, Any], *, ephemeral: bool) -> dict[str, Any]:
    if not ephemeral:
        return body
    return {**body, "flags": body.get("flags", 0) | MessageFlags.EPHEMERAL}


def _webhook_message(body: bytes) -> WebhookMessage:
    return decode(WebhookMessage, body)


def _from_callback[A](decode: Callable[[bytes], A]) -> Callable[[bytes], A]:
    def from_resource(body: bytes) -> A:
        resource = decoder(_CallbackResponse).decode(body).resource
        return decode(bytes(resource.message))

    return from_resource
