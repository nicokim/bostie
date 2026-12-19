import json
from datetime import UTC, datetime
from typing import Any

import msgspec
import pytest

from bostie import ui
from bostie._events import decode_event
from bostie.enums import (
    ApplicationIntegrationType,
    AttachmentFlags,
    ButtonStyle,
    ChannelFlags,
    ChannelType,
    ComponentType,
    EmbedFlags,
    EmbedType,
    GuildFeature,
    MenuActionItemStyle,
    MessageFlags,
    OptionType,
    ThumbnailSize,
)
from bostie.events import Ready
from bostie.file import File
from bostie.models import (
    ActionRow,
    AllowedMentions,
    Application,
    Attachment,
    AutocompleteInteraction,
    Button,
    Channel,
    ChannelSelect,
    Collapsible,
    CommandInteraction,
    CommandInteractionMetadata,
    ComponentData,
    ComponentInteraction,
    ComponentInteractionMetadata,
    Container,
    DisplayNameStyles,
    Embed,
    EmbedAudio,
    Entitlement,
    FileComponent,
    InteractionMetadata,
    LobbyMessage,
    MediaGallery,
    Member,
    Message,
    ModalInteractionMetadata,
    ModalSubmitInteraction,
    OverflowMenu,
    PartialChannel,
    PartialEntitlement,
    ResolvedMember,
    Role,
    Section,
    Separator,
    StringSelect,
    StringSelectData,
    SubmittedCheckbox,
    SubmittedColorPicker,
    SubmittedFileUpload,
    SubmittedLabel,
    SubmittedRadioGroup,
    SubmittedStringSelect,
    SubmittedTextDisplay,
    SubmittedTextInput,
    TextDisplay,
    Thumbnail,
    UnknownComponent,
    UnknownInteraction,
    User,
    UserSelect,
    build_message,
    decode,
    decode_interaction,
)
from bostie.models.base import decoder
from bostie.models.message import _decode_interaction_metadata, _message_body
from bostie.testing import payloads

FIXTURES = payloads._FIXTURES
MESSAGE = json.loads((FIXTURES / "events" / "MESSAGE_CREATE.json").read_bytes())
ROLE = json.loads((FIXTURES / "events" / "GUILD_ROLE_CREATE.json").read_bytes())["role"]


def payload(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def test_rest_results_keep_their_payload() -> None:
    data = payload("rest/message.json")

    value = decode(Message, data)

    assert value.raw_json is data
    assert value.raw == json.loads(data)


def test_nested_objects_have_no_raw_payload() -> None:
    message = decode(Message, payload("rest/message.json"))

    assert message.author.raw is None
    assert message.referenced_message is not None
    assert message.referenced_message.raw is None


def test_a_role_tag_sent_as_null_is_true_and_a_missing_one_false() -> None:
    tags = {"integration_id": "5", "premium_subscriber": None}

    booster = decode(Role, msgspec.json.encode(ROLE | {"tags": tags})).tags

    assert booster is not None
    assert (booster.integration_id, booster.bot_id) == (5, None)
    assert booster.premium_subscriber
    assert not booster.available_for_purchase
    assert not booster.guild_connections
    assert decode(Role, msgspec.json.encode(ROLE)).tags is None


def test_interaction_metadata_decodes_by_type_and_keeps_unknown_types() -> None:
    document = json.loads(payload("events/MESSAGE_CREATE.interaction.json"))
    shared = document["interaction_metadata"]["triggering_interaction_metadata"]
    run = {**shared, "type": 2, "target_message_id": "42"}

    modal = decode(Message, msgspec.json.encode(document)).interaction_metadata
    command = _decode_interaction_metadata(msgspec.json.encode(run))
    future = _decode_interaction_metadata(msgspec.json.encode(run | {"type": 9}))

    assert isinstance(modal, ModalInteractionMetadata)
    assert modal.user.id == 820774541721731073
    assert modal.authorizing_integration_owners == {
        ApplicationIntegrationType.GUILD_INSTALL: 1335172792320131073
    }
    component = modal.triggering_interaction_metadata
    assert isinstance(component, ComponentInteractionMetadata)
    assert component.interacted_message_id == 1564615190094217217
    assert isinstance(command, CommandInteractionMetadata)
    assert command.target_message_id == 42
    assert type(future) is InteractionMetadata
    assert decode(Message, payload("rest/message.json")).interaction_metadata is None


def test_a_link_preview_embed_decodes_its_components() -> None:
    text = {"type": 10, "content": "A preview"}
    preview = {"type": "components", "flags": 64, "components": [text]}

    link = decoder(Embed).decode(msgspec.json.encode(preview))

    assert link.flags == EmbedFlags.CONTAINS_GORE_CONTENT
    assert link.components == (TextDisplay(content="A preview"),)


def test_an_audio_link_preview_decodes_its_player() -> None:
    audio = {"url": "https://example.com/a.mp3", "content_type": "audio/mpeg"}

    embed = decoder(Embed).decode(
        msgspec.json.encode({"type": "audio", "audio": audio})
    )

    assert embed.type is EmbedType.AUDIO
    assert embed.audio == EmbedAudio(**audio)


def test_a_bot_join_message_names_who_added_the_bot() -> None:
    actor = MESSAGE["author"] | {"id": "42", "username": "admin"}

    joined = decode(Message, msgspec.json.encode(MESSAGE | {"type": 7, "actor": actor}))

    assert joined.actor is not None
    assert joined.actor.id == 42


def test_components_decode_known_types_and_keep_unknown_ones() -> None:
    data = payload("events/MESSAGE_CREATE.rich.json")

    buttons, selects, hologram = decode(Message, data).components

    assert isinstance(buttons, ActionRow)
    close, docs = buttons.components
    assert isinstance(close, Button)
    assert close.style is ButtonStyle.DANGER
    assert close.custom_id == "ticket:close:42"
    assert isinstance(docs, Button)
    assert docs.url == "https://bostie.dev/docs"
    assert isinstance(selects, ActionRow)
    (select,) = selects.components
    assert isinstance(select, StringSelect)
    assert select.type is ComponentType.STRING_SELECT
    assert [option.value for option in select.options] == [
        "ant",
        "butterfly",
        "lyrebird",
    ]
    assert isinstance(hologram, UnknownComponent)
    assert hologram.type == 99
    assert msgspec.json.decode(hologram.raw) == json.loads(data)["components"][2]


def test_components_v2_decode_into_their_models() -> None:
    message = decode(Message, payload("events/MESSAGE_CREATE.components_v2.json"))

    container, file, collapsible = message.components

    assert isinstance(container, Container)
    assert (container.type, container.accent_color) == (ComponentType.CONTAINER, 703487)
    heading, gallery, separator, section, buttons, picker = container.components
    assert isinstance(heading, TextDisplay)
    assert heading.content == "# You have encountered a wild coyote!"
    assert isinstance(gallery, MediaGallery)
    (item,) = gallery.items
    assert (item.media.width, item.media.content_type) == (1600, "image/webp")
    assert isinstance(separator, Separator)
    assert (separator.divider, separator.spacing) == (True, 2)
    assert isinstance(section, Section)
    assert [type(child) for child in section.components] == [TextDisplay]
    assert isinstance(section.accessory, Thumbnail)
    assert section.accessory.description == "A wild coyote"
    assert section.accessory.size is ThumbnailSize.LARGE
    assert isinstance(buttons, ActionRow)
    *_, menu = buttons.components
    assert [type(child) for child in buttons.components] == [
        Button,
        Button,
        OverflowMenu,
    ]
    assert isinstance(menu, OverflowMenu)
    (group,) = menu.groups
    photo, facts = group.components
    assert (group.label, photo.custom_id, facts.style) == (
        "More",
        "take_photo",
        MenuActionItemStyle.LINK,
    )
    assert isinstance(picker, ActionRow)
    (where,) = picker.components
    assert isinstance(where, ChannelSelect)
    assert where.channel_types == (
        ChannelType.GUILD_VOICE,
        ChannelType.GUILD_STAGE_VOICE,
    )
    assert where.default_values[0].id == 1335173547294851073
    assert isinstance(file, FileComponent)
    assert (file.name, file.size, file.file.attachment_id) == (
        "manual.pdf",
        482113,
        message.attachments[0].id,
    )
    assert isinstance(collapsible, Collapsible)
    (tips,) = collapsible.items
    assert (tips.label, tips.expanded) == ("How to stay safe", True)
    assert [type(child) for child in tips.components] == [TextDisplay]


def test_a_component_with_a_changed_shape_does_not_hide_its_siblings() -> None:
    message = msgspec.json.decode(payload("events/MESSAGE_CREATE.rich.json"))
    message["components"][0]["components"][0]["style"] = "very red"

    row = decode(Message, msgspec.json.encode(message)).components[0]

    assert isinstance(row, ActionRow)
    changed, docs = row.components
    assert isinstance(changed, UnknownComponent)
    assert changed.type == ComponentType.BUTTON
    assert isinstance(docs, Button)


def test_reencoding_writes_components_back_unchanged() -> None:
    data = payload("events/MESSAGE_CREATE.rich.json")
    message = decode(Message, data)
    original = json.loads(data)["components"]

    body, _ = build_message(components=message.components)

    assert msgspec.json.decode(msgspec.json.encode(message))["components"] == original
    assert msgspec.json.decode(msgspec.json.encode(body))["components"] == original


def test_a_decoded_select_sent_back_keeps_its_default_values() -> None:
    default = {"id": "820774541721731073", "type": "user"}
    select = {"type": 5, "custom_id": "who", "default_values": [default]}
    row = {"type": 1, "components": [select]}
    message = decode(Message, msgspec.json.encode(MESSAGE | {"components": [row]}))
    decoded_row = message.components[0]
    assert isinstance(decoded_row, ActionRow)
    child = decoded_row.components[0]
    assert isinstance(child, UserSelect)

    body, _ = build_message(components=[msgspec.structs.replace(child, disabled=True)])

    sent = msgspec.json.decode(msgspec.json.encode(body))["components"][0]
    assert sent["default_values"] == [{"id": 820774541721731073, "type": "user"}]
    assert sent["disabled"] is True


def test_a_component_interaction_links_its_message_to_the_guild() -> None:
    interaction = decode(
        ComponentInteraction, payload("events/INTERACTION_CREATE.button.json")
    )
    message = interaction.message

    assert message.jump_url == (
        f"https://discord.com/channels/{interaction.guild_id}/"
        f"{message.channel_id}/{message.id}"
    )
    assert message.referenced_message is not None
    assert message.referenced_message.guild_id == interaction.guild_id
    assert decode(Message, payload("rest/message.json")).jump_url.startswith(
        "https://discord.com/channels/@me/"
    )


def test_resolved_options_convert_to_their_models() -> None:
    resolved = decode(
        CommandInteraction, payload("events/INTERACTION_CREATE.command.json")
    ).data.resolved

    member = ResolvedMember._from_resolved(resolved, 820774541721731073)
    user = User._from_resolved(resolved, 308882807193731073)
    role = Role._from_resolved(resolved, 1335174302269571073)
    channel = PartialChannel._from_resolved(resolved, 1335173547294851073)
    attachment = Attachment._from_resolved(resolved, 1564609863064092673)

    assert member is not None
    assert member.user.username == "linus"
    assert member.permissions == 1817464907619905
    assert user is not None
    assert user.global_name == "Ada"
    assert role is not None
    assert role.name == "Moderator"
    assert channel is not None
    assert channel.type is ChannelType.GUILD_VOICE
    assert channel.app_permissions == 4069281901182529
    assert attachment is not None
    assert attachment.ephemeral is True
    assert ResolvedMember._from_resolved(resolved, 1) is None


def test_option_values_keep_their_json_types() -> None:
    data = decode(
        CommandInteraction, payload("events/INTERACTION_CREATE.command.json")
    ).data
    (group,) = data.options
    (subcommand,) = group.options

    values = {option.name: option.value for option in subcommand.options}

    assert group.type is OptionType.SUB_COMMAND_GROUP
    assert subcommand.type is OptionType.SUB_COMMAND
    assert values["mode"] == "thorough"
    assert values["count"] == 7
    assert values["ratio"] == 0.75
    assert values["loud"] is True
    assert values["target"] == "820774541721731073"


def test_the_user_comes_from_the_member_in_guilds_and_the_user_in_dms() -> None:
    guild = decode(
        CommandInteraction, payload("events/INTERACTION_CREATE.command.json")
    )
    dm = decode(
        CommandInteraction, payload("events/INTERACTION_CREATE.command_dm.json")
    )

    assert guild.member is not None
    assert guild.user is guild.member.user
    assert guild.user.username == "grace"
    assert dm.user.username == "grace"
    assert dm.member is None
    assert ResolvedMember._from_resolved(dm.data.resolved, 820774541721731073) is None
    assert User._from_resolved(dm.data.resolved, 820774541721731073) is not None


def test_interactions_decode_by_type_and_unknown_types_keep_their_payload() -> None:
    names = ("command", "button", "select", "autocomplete", "modal")
    future = json.loads(payload("events/INTERACTION_CREATE.command.json")) | {
        "type": 99
    }

    command, button, select, autocomplete, modal = (
        decode_interaction(payload(f"events/INTERACTION_CREATE.{name}.json"))
        for name in names
    )
    unknown = decode_interaction(msgspec.json.encode(future))

    assert isinstance(command, CommandInteraction)
    assert isinstance(button, ComponentInteraction)
    assert button.data.custom_id == "ticket:close:42"
    assert button.data.component_type is ComponentType.BUTTON
    assert len(button.message.components) == 3
    assert type(button.data) is ComponentData
    assert isinstance(select, ComponentInteraction)
    assert isinstance(select.data, StringSelectData)
    assert select.data.values == ("ant", "lyrebird")
    assert isinstance(autocomplete, AutocompleteInteraction)
    assert [option.focused for option in autocomplete.data.options] == [False, True]
    assert isinstance(modal, ModalSubmitInteraction)
    assert (modal.data.custom_id, modal.user.id) == ("feedback:42", 820774541721731073)
    assert modal.token
    assert isinstance(unknown, UnknownInteraction)
    assert unknown.type == 99
    assert unknown.raw == future


def test_an_interaction_carries_its_guild_owners_and_entitlements() -> None:
    document = json.loads(payload("events/INTERACTION_CREATE.command.json"))
    (paid,) = document["entitlements"]
    test = {key: value for key, value in paid.items() if not key.endswith("_at")}
    document["entitlements"].append(test)

    interaction = decode(CommandInteraction, msgspec.json.encode(document))

    assert interaction.guild is not None
    assert interaction.guild.id == interaction.guild_id
    assert GuildFeature.ROLE_ICONS in interaction.guild.features
    assert interaction.authorizing_integration_owners == {
        ApplicationIntegrationType.GUILD_INSTALL: interaction.guild_id
    }
    subscription, test_entitlement = interaction.entitlements
    assert isinstance(subscription, Entitlement)
    assert subscription.ends_at == datetime(2026, 11, 1, 9, tzinfo=UTC)
    assert type(test_entitlement) is PartialEntitlement


def test_a_modal_submit_decodes_each_answer_inside_its_label() -> None:
    document = json.loads(payload("events/INTERACTION_CREATE.modal.json"))
    document["data"]["components"].append({"type": 99, "id": 10})

    modal = decode(ModalSubmitInteraction, msgspec.json.encode(document))

    display, *labels, future = modal.data.components
    answers = [label.component for label in labels if isinstance(label, SubmittedLabel)]
    assert display == SubmittedTextDisplay(id=1)
    assert answers == [
        SubmittedTextInput(
            id=3, custom_id="feedback", value="The new queue command is great"
        ),
        SubmittedRadioGroup(id=5, custom_id="rating", value="great"),
        SubmittedFileUpload(
            id=7, custom_id="screenshots", values=(1564615271093121025,)
        ),
        SubmittedCheckbox(id=9, custom_id="subscribe", value=True),
        SubmittedStringSelect(id=11, custom_id="topics", values=("queue", "voice")),
        SubmittedColorPicker(id=13, custom_id="accent", value=0x57F287),
    ]
    assert modal.data.resolved.attachments[1564615271093121025].filename == (
        "queue.png"
    )
    assert isinstance(future, UnknownComponent)
    assert future.type == 99
    assert modal.message is None


def test_obfuscation_is_read_from_the_flags_not_the_name() -> None:
    obfuscated = decode(Channel, payload("events/CHANNEL_UPDATE.obfuscated.json"))
    named_like_it = msgspec.structs.replace(obfuscated, flags=ChannelFlags(0))

    assert obfuscated.obfuscated
    assert not named_like_it.obfuscated


def test_an_application_carries_its_guild() -> None:
    app = json.loads(payload("rest/application_me.json"))
    app["guild"] = json.loads(payload("rest/guild.json"))

    application = decode(Application, msgspec.json.encode(app))

    assert application.guild is not None
    assert application.guild.name == app["guild"]["name"]


def test_mentions_and_display_names() -> None:
    member = decode(Member, payload("rest/member.json"))
    user = decode(User, payload("rest/user.json"))
    role = decode(Role, msgspec.json.encode(ROLE | {"id": "42"}))
    channel = decode(Channel, b'{"id": "7", "type": 0}')

    assert user.mention == "<@308882807193731073>"
    assert member.mention == "<@820774541721731073>"
    assert role.mention == "<@&42>"
    assert channel.mention == "<#7>"
    assert user.display_name == "Ada"
    assert msgspec.structs.replace(user, global_name=None).display_name == user.username
    assert member.display_name == "linus"
    assert msgspec.structs.replace(member, nick="Lin").display_name == "Lin"


def test_the_newer_user_member_lobby_and_ready_fields_decode() -> None:
    forward = decode(Message, payload("events/MESSAGE_CREATE.forward.json"))
    user = decode(User, payload("rest/user.json"))
    until = {"unusual_dm_activity_until": "2026-11-20T00:00:00+00:00"}
    member = decode(Member, msgspec.json.encode(payloads.member() | until))
    edited = {"timestamp": "2026-11-01T10:00:00+00:00", "edited_timestamp": None}
    lobby = decode(
        LobbyMessage,
        msgspec.json.encode(
            {
                "id": "1",
                "type": 0,
                "content": "gg",
                "lobby_id": "2",
                "channel_id": "2",
                "author": payloads.user(),
                "flags": 0,
            }
            | edited
        ),
    )
    ready = decode_event(Ready, 0, payload("events/READY.json"))

    (mentioned,) = forward.message_snapshots[0].message.mentions
    assert mentioned.member is not None
    assert mentioned.member.joined_at == datetime(
        2025, 4, 18, 19, 3, 11, 987000, tzinfo=UTC
    )
    assert user.display_name_styles == DisplayNameStyles(
        font_id=3, effect_id=4, colors=(0xFFFFFF,)
    )
    assert member.unusual_dm_activity_until == datetime(2026, 11, 20, tzinfo=UTC)
    assert (lobby.timestamp, lobby.edited_timestamp) == (
        datetime(2026, 11, 1, 10, tzinfo=UTC),
        None,
    )
    assert ready is not None
    assert (ready.v, ready.resume_gateway_url) == (
        10,
        "wss://gateway-us-east1-d.discord.gg",
    )


def test_a_messages_author_member_joins_its_member_and_author() -> None:
    message = decode(Message, payload("events/MESSAGE_CREATE.json"))
    member = message.author_member

    assert member is not None
    assert message.member is not None
    assert (member.user, member.flags) == (message.author, message.member.flags)
    assert msgspec.structs.replace(message, member=None).author_member is None


def test_build_message_sets_only_the_given_parts() -> None:
    assert build_message("hello") == ({"content": "hello"}, ())
    assert build_message(components=[], embeds=[]) == (
        {"components": [], "embeds": []},
        (),
    )
    assert build_message(tts=False, flags=MessageFlags.SUPPRESS_EMBEDS) == (
        {"tts": False, "flags": MessageFlags.SUPPRESS_EMBEDS},
        (),
    )
    misspelled: dict[str, Any] = {"embed": Embed(title="x")}
    with pytest.raises(TypeError, match="unexpected message parts: embed"):
        build_message(**misspelled)


def test_build_message_lists_files_as_attachments() -> None:
    files = [File("log.txt", b"ok"), File("chart.png", b"\x89PNG", "Weekly chart")]

    body, sent = build_message("report", files=files, reply_to=1564609610244030465)

    assert sent is files
    assert msgspec.json.decode(msgspec.json.encode(body)) == {
        "content": "report",
        "message_reference": {"type": 0, "message_id": 1564609610244030465},
        "attachments": [
            {"id": 0, "filename": "log.txt"},
            {"id": 1, "filename": "chart.png", "description": "Weekly chart"},
        ],
    }


def test_a_file_with_a_waveform_makes_a_voice_message_alone() -> None:
    voice = File("hi.ogg", b"OggS", duration_secs=1.5, waveform=b"\x00\x80\xff")

    body, _ = build_message(files=[voice], flags=MessageFlags.SUPPRESS_NOTIFICATIONS)

    assert msgspec.json.decode(msgspec.json.encode(body)) == {
        "flags": MessageFlags.IS_VOICE_MESSAGE | MessageFlags.SUPPRESS_NOTIFICATIONS,
        "attachments": [
            {"id": 0, "filename": "hi.ogg", "duration_secs": 1.5, "waveform": "AID/"}
        ],
    }
    for parts in ({"content": "hi"}, {"files": [voice, File("a.txt", b"")]}):
        with pytest.raises(ValueError, match="voice message"):
            _message_body(None, {"files": [voice], **parts})


def test_empty_allowed_mentions_silence_every_mention() -> None:
    body, _ = build_message("@everyone", allowed_mentions=AllowedMentions(parse=()))

    assert msgspec.json.encode(body) == (
        b'{"content":"@everyone","allowed_mentions":{"parse":[]}}'
    )


@pytest.mark.parametrize(
    ("given", "sent"),
    [
        ({}, AllowedMentions(parse=("users", "roles"))),
        (
            {"allowed_mentions": AllowedMentions(replied_user=True)},
            AllowedMentions(parse=("users", "roles"), replied_user=True),
        ),
        (
            {"allowed_mentions": AllowedMentions(users=(5,))},
            AllowedMentions(parse=("roles",), users=(5,)),
        ),
        (
            {"allowed_mentions": AllowedMentions(parse=("everyone",))},
            AllowedMentions(parse=("everyone",)),
        ),
        ({"allowed_mentions": None}, None),
    ],
    ids=["default", "replied user", "listed users", "parse", "cleared"],
)
def test_a_message_changes_only_the_mentions_it_sets_over_the_default(
    given: dict[str, AllowedMentions | None], sent: AllowedMentions | None
) -> None:
    default = AllowedMentions(parse=("users", "roles"))

    body, _ = _message_body("hi", given, mentions=default)

    assert body["allowed_mentions"] == sent


def test_build_message_never_writes_raw_payloads() -> None:
    message = decode(Message, payload("events/MESSAGE_CREATE.rich.json"))

    body, _ = build_message(
        "copy",
        embeds=[*message.embeds, Embed(title="new"), {"title": "dict"}],
        components=message.components,
        allowed_mentions=AllowedMentions(users=(820774541721731073,)),
    )

    assert b"__bostie_raw__" not in msgspec.json.encode(body)


def test_an_edit_body_keeps_listed_attachments_and_sends_none_as_null() -> None:
    kept = decode(Message, payload("events/MESSAGE_CREATE.rich.json")).attachments[0]
    hidden = msgspec.structs.replace(
        kept, description="Alt text", flags=AttachmentFlags.IS_SPOILER
    )
    new = File("new.png", b"", spoiler=True, title="New chart")

    body, _ = _message_body(None, {"files": [new], "attachments": [hidden, 42]})

    assert body == {
        "attachments": [
            {"id": kept.id, "description": "Alt text", "is_spoiler": True},
            {"id": 42},
            {"id": 0, "filename": "new.png", "title": "New chart", "is_spoiler": True},
        ]
    }
    cleared = {"content": None, "embeds": None, "attachments": None}
    assert _message_body(None, cleared)[0] == cleared
    assert _message_body(None, {"attachments": []})[0] == {"attachments": []}
    assert "attachments" not in _message_body("text only", {})[0]


def test_v2_components_set_their_flag_and_clear_or_refuse_content() -> None:
    received = UnknownComponent(type=17, raw=msgspec.Raw(b'{"type":17}'))
    legacy_row = ui.row(ui.button("Go", custom_id="go"))
    menu = ui.overflow_menu(ui.menu_group(ui.menu_item("Kick", custom_id="kick")))

    with_text, _ = build_message(
        components=[ui.text("hi")], flags=MessageFlags.SUPPRESS_NOTIFICATIONS
    )
    resent, _ = build_message(components=[received])
    legacy, _ = build_message("hi", components=[legacy_row])

    v2 = MessageFlags.IS_COMPONENTS_V2
    assert with_text == {
        "components": [ui.text("hi")],
        "flags": v2 | MessageFlags.SUPPRESS_NOTIFICATIONS,
        "content": None,
        "embeds": [],
    }
    assert resent["flags"] == v2
    assert build_message(flags=v2)[0] == {"flags": v2, "content": None, "embeds": []}
    assert legacy.keys() == {"content", "components"}
    assert build_message(components=[ui.row(menu)])[0]["flags"] == v2
    with pytest.raises(ValueError, match="Components V2"):
        build_message("hi", components=[ui.text("hi")])
    with pytest.raises(ValueError, match="Components V2"):
        build_message(embeds=[Embed(title="x")], flags=v2)
    with pytest.raises(ValueError, match="Components V2"):
        _message_body(None, {"components": [ui.text("hi")], "sticker_ids": [1]})
