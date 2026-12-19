import re
from collections.abc import Callable, Iterable
from typing import Literal, Self, cast

import msgspec

from bostie.enums import (
    ButtonStyle,
    ChannelType,
    ComponentType,
    ContentScanMetadataFlags,
    MenuActionItemStyle,
    ThumbnailSize,
    UnfurledMediaItemFlags,
)
from bostie.models.base import (
    Builder,
    MaybeSnowflake,
    Model,
    Snowflake,
    decoder,
)
from bostie.models.expressions import Emoji

_CUSTOM_EMOJI = re.compile(r"(?:(a)?:)?(\w+):(\d+)", re.ASCII)


class _TypeTag(msgspec.Struct, gc=False):
    """A payload's `type` field alone, read before choosing its model."""

    type: int | None = None


class PartialEmoji(Builder, MaybeSnowflake, kw_only=True):
    """A custom emoji by id, or a unicode emoji by name."""

    id: int | None = None
    name: str | None = None
    animated: bool | None = None

    @classmethod
    def parse(cls, text: str) -> Self:
        """Custom emoji from `<:name:id>`, `<a:name:id>` or `name:id`, else unicode."""
        inner = text[1:-1] if text.startswith("<") and text.endswith(">") else text
        custom = _CUSTOM_EMOJI.fullmatch(inner)
        if custom is None:
            return cls(name=text)
        animated, name, id = custom.groups()
        return cls(id=int(id), name=name, animated=animated is not None)


type AnyEmoji = str | PartialEmoji | Emoji


class _Component(Builder, kw_only=True, tag_field="type"):
    id: int | None = None

    @property
    def type(self) -> ComponentType:
        return ComponentType(cast("int", type(self).__struct_config__.tag))


class ActionRow(_Component, kw_only=True, tag=ComponentType.ACTION_ROW.value):
    _components: tuple[msgspec.Raw, ...] = msgspec.field(name="components")

    @property
    def components(self) -> "tuple[Component, ...]":
        return decode_components(self._components)


class Button(_Component, kw_only=True, tag=ComponentType.BUTTON.value):
    style: ButtonStyle
    label: str | None = None
    emoji: PartialEmoji | None = None
    custom_id: str | None = None
    sku_id: int | None = None
    url: str | None = None
    disabled: bool | None = None


class SelectOption(Builder, kw_only=True):
    label: str
    value: str
    description: str | None = None
    emoji: PartialEmoji | None = None
    default: bool | None = None


type SelectDefaultType = Literal["user", "role", "channel"]


class SelectDefaultValue(Builder, Snowflake, kw_only=True):
    """A user, role or channel a select shows as already chosen."""

    id: int
    type: SelectDefaultType


class _Select(_Component, kw_only=True):
    custom_id: str
    placeholder: str | None = None
    min_values: int | None = None
    max_values: int | None = None
    disabled: bool | None = None


class StringSelect(_Select, kw_only=True, tag=ComponentType.STRING_SELECT.value):
    options: tuple[SelectOption, ...]


class _EntitySelect(_Select, kw_only=True):
    default_values: tuple[SelectDefaultValue, ...] = ()


class UserSelect(_EntitySelect, kw_only=True, tag=ComponentType.USER_SELECT.value):
    pass


class RoleSelect(_EntitySelect, kw_only=True, tag=ComponentType.ROLE_SELECT.value):
    pass


class MentionableSelect(
    _EntitySelect, kw_only=True, tag=ComponentType.MENTIONABLE_SELECT.value
):
    pass


class ChannelSelect(
    _EntitySelect, kw_only=True, tag=ComponentType.CHANNEL_SELECT.value
):
    channel_types: tuple[ChannelType, ...] = ()


class ContentScanMetadata(Builder, kw_only=True):
    """What Discord's content scan found in a media item."""

    flags: ContentScanMetadataFlags


class UnfurledMediaItem(Builder, kw_only=True):
    """An image, video or file shown by a component; only `url` is set when sending."""

    url: str
    proxy_url: str | None = None
    height: int | None = None
    width: int | None = None
    placeholder: str | None = None
    placeholder_version: int | None = None
    content_type: str | None = None
    flags: UnfurledMediaItemFlags | None = None
    content_scan_metadata: ContentScanMetadata | None = None
    attachment_id: int | None = None


class Section(_Component, kw_only=True, tag=ComponentType.SECTION.value):
    """Text components with a button or thumbnail beside them."""

    _components: tuple[msgspec.Raw, ...] = msgspec.field(name="components")
    _accessory: msgspec.Raw = msgspec.field(name="accessory")

    @property
    def components(self) -> "tuple[Component, ...]":
        return decode_components(self._components)

    @property
    def accessory(self) -> "Component":
        return _decode_component(self._accessory)


class TextDisplay(_Component, kw_only=True, tag=ComponentType.TEXT_DISPLAY.value):
    content: str


class Thumbnail(_Component, kw_only=True, tag=ComponentType.THUMBNAIL.value):
    media: UnfurledMediaItem
    description: str | None = None
    spoiler: bool | None = None
    size: ThumbnailSize | None = None


class MediaGalleryItem(Builder, kw_only=True):
    media: UnfurledMediaItem
    description: str | None = None
    spoiler: bool | None = None


class MediaGallery(_Component, kw_only=True, tag=ComponentType.MEDIA_GALLERY.value):
    items: tuple[MediaGalleryItem, ...]


class FileComponent(_Component, kw_only=True, tag=ComponentType.FILE.value):
    """A file attached to the message, shown in its place among the components."""

    file: UnfurledMediaItem
    spoiler: bool | None = None
    name: str | None = None
    size: int | None = None


class Separator(_Component, kw_only=True, tag=ComponentType.SEPARATOR.value):
    divider: bool | None = None
    spacing: int | None = None


class Container(_Component, kw_only=True, tag=ComponentType.CONTAINER.value):
    _components: tuple[msgspec.Raw, ...] = msgspec.field(name="components")
    accent_color: int | None = None
    spoiler: bool | None = None

    @property
    def components(self) -> "tuple[Component, ...]":
        return decode_components(self._components)


class CollapsibleItem(Builder, kw_only=True):
    """One labelled part of a collapsible, with the components it shows when open."""

    label: str
    _components: tuple[msgspec.Raw, ...] = msgspec.field(name="components")
    description: str | None = None
    expanded: bool | None = None

    @property
    def components(self) -> "tuple[Component, ...]":
        return decode_components(self._components)


class Collapsible(_Component, kw_only=True, tag=ComponentType.COLLAPSIBLE.value):
    """Items each user opens and closes on their own client."""

    items: tuple[CollapsibleItem, ...]


class MenuActionItem(
    _Component, kw_only=True, tag=ComponentType.MENU_ACTION_ITEM.value
):
    """One action of an overflow menu: a `custom_id` sent to the bot, or a `url`."""

    label: str
    style: MenuActionItemStyle | None = None
    custom_id: str | None = None
    description: str | None = None
    url: str | None = None
    emoji: PartialEmoji | None = None
    disabled: bool | None = None


class OverflowMenuGroup(Builder, kw_only=True):
    components: tuple[MenuActionItem, ...]
    label: str | None = None


class OverflowMenu(_Component, kw_only=True, tag=ComponentType.OVERFLOW_MENU.value):
    """A button that opens grouped menu action items."""

    groups: tuple[OverflowMenuGroup, ...]


class UnknownComponent(msgspec.Struct, kw_only=True, frozen=True, gc=False):
    """A component bostie cannot model; `raw` is sent back unchanged."""

    type: int | None
    raw: msgspec.Raw


type KnownComponent = (
    ActionRow
    | Button
    | StringSelect
    | UserSelect
    | RoleSelect
    | MentionableSelect
    | ChannelSelect
    | Section
    | TextDisplay
    | Thumbnail
    | MediaGallery
    | FileComponent
    | Separator
    | Container
    | Collapsible
    | OverflowMenu
    | MenuActionItem
)
type Component = KnownComponent | UnknownComponent


class _Submitted(Model, kw_only=True, tag_field="type"):
    id: int


class SubmittedTextDisplay(
    _Submitted, kw_only=True, tag=ComponentType.TEXT_DISPLAY.value
):
    """A text display of a submitted modal, which carries no answer."""


class SubmittedLabel(_Submitted, kw_only=True, tag=ComponentType.LABEL.value):
    """A label of a submitted modal and the answered component inside it."""

    _component: msgspec.Raw = msgspec.field(name="component")

    @property
    def component(self) -> "SubmittedComponent":
        return _decode_submitted(self._component)


class SubmittedInput(_Submitted, kw_only=True):
    """What the user answered in one component of a modal."""

    custom_id: str


class SubmittedTextInput(
    SubmittedInput, kw_only=True, tag=ComponentType.TEXT_INPUT.value
):
    value: str


class SubmittedValues(SubmittedInput, kw_only=True):
    """The options picked in a string select or a checkbox group."""

    values: tuple[str, ...]


class SubmittedIds(SubmittedInput, kw_only=True):
    """The users, roles or channels picked in a select, or the files uploaded."""

    values: tuple[int, ...]


class SubmittedStringSelect(
    SubmittedValues, kw_only=True, tag=ComponentType.STRING_SELECT.value
):
    pass


class SubmittedUserSelect(
    SubmittedIds, kw_only=True, tag=ComponentType.USER_SELECT.value
):
    pass


class SubmittedRoleSelect(
    SubmittedIds, kw_only=True, tag=ComponentType.ROLE_SELECT.value
):
    pass


class SubmittedMentionableSelect(
    SubmittedIds, kw_only=True, tag=ComponentType.MENTIONABLE_SELECT.value
):
    pass


class SubmittedChannelSelect(
    SubmittedIds, kw_only=True, tag=ComponentType.CHANNEL_SELECT.value
):
    pass


class SubmittedFileUpload(
    SubmittedIds, kw_only=True, tag=ComponentType.FILE_UPLOAD.value
):
    pass


class SubmittedRadioGroup(
    SubmittedInput, kw_only=True, tag=ComponentType.RADIO_GROUP.value
):
    value: str | None


class SubmittedCheckboxGroup(
    SubmittedValues, kw_only=True, tag=ComponentType.CHECKBOX_GROUP.value
):
    pass


class SubmittedCheckbox(SubmittedInput, kw_only=True, tag=ComponentType.CHECKBOX.value):
    value: bool


class SubmittedColorPicker(
    SubmittedInput, kw_only=True, tag=ComponentType.COLOR_PICKER.value
):
    value: int | None


type KnownSubmitted = (
    SubmittedTextDisplay
    | SubmittedLabel
    | SubmittedTextInput
    | SubmittedStringSelect
    | SubmittedUserSelect
    | SubmittedRoleSelect
    | SubmittedMentionableSelect
    | SubmittedChannelSelect
    | SubmittedFileUpload
    | SubmittedRadioGroup
    | SubmittedCheckboxGroup
    | SubmittedCheckbox
    | SubmittedColorPicker
)
type SubmittedComponent = KnownSubmitted | UnknownComponent


def decode_components(raws: Iterable[msgspec.Raw]) -> tuple[Component, ...]:
    """Decode components; those of unknown type or shape become `UnknownComponent`."""
    return tuple(_decode_component(raw) for raw in raws)


def decode_submitted(raws: Iterable[msgspec.Raw]) -> tuple[SubmittedComponent, ...]:
    """Decode a modal's answered components; unknown ones become `UnknownComponent`."""
    return tuple(_decode_submitted(raw) for raw in raws)


def _decode_component(raw: msgspec.Raw) -> Component:
    known: msgspec.json.Decoder[KnownComponent] = decoder(KnownComponent.__value__)
    return _known_or_unknown(known.decode, raw)


def _decode_submitted(raw: msgspec.Raw) -> SubmittedComponent:
    known: msgspec.json.Decoder[KnownSubmitted] = decoder(KnownSubmitted.__value__)
    return _known_or_unknown(known.decode, raw)


def _known_or_unknown[C](
    decode: Callable[[msgspec.Raw], C], raw: msgspec.Raw
) -> C | UnknownComponent:
    try:
        return decode(raw)
    except msgspec.ValidationError:
        return UnknownComponent(type=_component_type(raw), raw=raw)


def _component_type(raw: msgspec.Raw) -> int | None:
    try:
        return decoder(_TypeTag).decode(raw).type
    except msgspec.ValidationError:
        return None
