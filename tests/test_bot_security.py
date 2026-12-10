import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
from pydantic_ai.messages import ModelRequest, UserPromptPart
from sqlmodel import Session, select

from chloride.bot import CHANNEL_TOOL_NAMES, ChlorideBot, _command_attribution, _history_without_live_context, _reply_or_send, creation
from chloride.config import Config, Tier
from chloride.history import GuildSettings, Message, init_db


def _config(**kwargs):
    return Config(AI_MODEL_NAME='test:model', **kwargs)


def test_slash_command_surface_excludes_removed_commands(tmp_path):
    bot = ChlorideBot(
        _config(DB_PATH=f"sqlite:///{tmp_path / 'bot.db'}"),
        SimpleNamespace(),
        'test:model',
        init_db(f"sqlite:///{tmp_path / 'bot.db'}"),
        intents=discord.Intents.none(),
    )

    names = {command.name for command in bot.tree.get_commands()}

    assert {'ask', 'status', 'permissions', 'reset'} <= names
    assert {'channel-list', 'channel-create', 'channel-edit', 'channel-delete'} <= names
    assert {
        'search', 'summarize', 'analyze', 'preview', 'image', 'edit-image', 'reboot',
        'always-reply', 'always-reply-list', 'setup', 'settings',
    } <= names
    assert {'guide', 'interrupt'}.isdisjoint(names)
    assert bot.allowed_mentions.everyone is False
    assert bot.allowed_mentions.users is False
    assert bot.allowed_mentions.roles is False
    asyncio.run(bot.close())


def test_configured_admin_role_is_used_for_global_permissions():
    config = _config(TIERS={
        'admin': Tier(allowed_roles_or_user_ids=[7], allowed_tools=['*']),
        'default': Tier(),
    })
    bot = object.__new__(ChlorideBot)
    bot.config = config
    user = SimpleNamespace(id=42, roles=[SimpleNamespace(id=7)])

    assert bot._global_tier(user).can_use_tool('run_code')


def test_reboot_rejects_server_admin_without_global_access():
    bot = object.__new__(ChlorideBot)
    bot.config = _config(TIERS={'default': Tier()})
    bot.application_info = AsyncMock(return_value=SimpleNamespace(owner=SimpleNamespace(id=99)))
    guild = SimpleNamespace(id=10, owner_id=42)
    user = SimpleNamespace(
        id=42,
        roles=[],
        guild=guild,
        guild_permissions=SimpleNamespace(administrator=True),
    )

    assert asyncio.run(bot._is_bot_admin_or_owner(user)) is False


def test_reboot_accepts_application_owner():
    bot = object.__new__(ChlorideBot)
    bot.config = _config(TIERS={'default': Tier()})
    bot.application_info = AsyncMock(return_value=SimpleNamespace(owner=SimpleNamespace(id=42)))
    user = SimpleNamespace(id=42, roles=[])

    assert asyncio.run(bot._is_bot_admin_or_owner(user)) is True


def test_reboot_respects_explicit_tool_denial():
    bot = object.__new__(ChlorideBot)
    bot.config = _config(TIERS={
        'admin': Tier(allowed_roles_or_user_ids=[42], allowed_tools=['*', '!trigger_reboot']),
        'default': Tier(),
    })
    bot.application_info = AsyncMock(return_value=SimpleNamespace(owner=SimpleNamespace(id=99)))
    user = SimpleNamespace(id=42, roles=[])

    assert asyncio.run(bot._is_bot_admin_or_owner(user)) is False


def test_server_admin_chat_does_not_change_global_tool_tier():
    config = _config(TIERS={'default': Tier(allow_chat=False)})
    bot = object.__new__(ChlorideBot)
    bot.config = config
    guild = SimpleNamespace(id=10, owner_id=99)
    user = SimpleNamespace(
        id=42,
        guild=guild,
        guild_permissions=SimpleNamespace(administrator=True),
        roles=[],
    )

    allowed, tier = bot._may_chat(user)

    assert allowed
    assert tier.can_use_tool('run_code') is False
    assert tier.can_use_tool(CHANNEL_TOOL_NAMES['create']) is False


def test_event_dispatch_only_runs_automation_for_matching_guild(monkeypatch):
    scheduled = []
    bot = object.__new__(ChlorideBot)
    bot.ev_automations = {
        'member_join': [
            {'name': 'same', 'guild_id': 10},
            {'name': 'other', 'guild_id': 20},
        ],
    }
    bot._running_automations = set()
    bot.loop = SimpleNamespace(create_task=lambda coroutine: scheduled.append(coroutine.close()))
    monkeypatch.setattr(discord.Client, 'dispatch', lambda *args, **kwargs: None)
    monkeypatch.setattr(bot, '_run_event_automation', lambda automation, args: _empty_coroutine())
    member = SimpleNamespace(guild=SimpleNamespace(id=10))

    bot.dispatch('member_join', member)

    assert len(scheduled) == 1


def test_event_dispatch_reserves_automation_before_task_starts(monkeypatch):
    scheduled = []
    bot = object.__new__(ChlorideBot)
    bot.ev_automations = {'member_join': [{'name': 'once', 'guild_id': 10}]}
    bot._running_automations = set()
    bot.loop = SimpleNamespace(create_task=lambda coroutine: scheduled.append(coroutine.close()))
    monkeypatch.setattr(discord.Client, 'dispatch', lambda *args, **kwargs: None)
    monkeypatch.setattr(bot, '_run_event_automation', lambda automation, args: _empty_coroutine())
    member = SimpleNamespace(guild=SimpleNamespace(id=10))

    bot.dispatch('member_join', member)
    bot.dispatch('member_join', member)

    assert len(scheduled) == 1


def test_direct_guild_event_argument_is_detected():
    guild = MagicMock(spec=discord.Guild)
    guild.id = 10

    assert ChlorideBot._event_guild_id((guild,)) == 10


def test_authored_capabilities_require_global_authoring_permission(monkeypatch):
    load_active = MagicMock(return_value=['capability'])
    monkeypatch.setattr(type(creation.store), 'load_active', load_active)

    assert ChlorideBot._active_capabilities(Tier(), True) == []
    assert ChlorideBot._active_capabilities(Tier(allowed_tools=['author_capability']), True) == ['capability']
    assert ChlorideBot._active_capabilities(Tier(allowed_tools=['author_capability']), False) == []
    load_active.assert_called_once_with()


def test_blocked_users_are_rejected_from_management_commands(monkeypatch):
    bot = object.__new__(ChlorideBot)
    bot.engine = object()
    bot._ephemeral = AsyncMock()
    interaction = SimpleNamespace(user=SimpleNamespace(id=42))
    monkeypatch.setattr('chloride.bot.moderation.is_blocked', lambda engine, user_id: (True, 'blocked'))

    assert asyncio.run(bot._reject_blocked(interaction)) is True
    bot._ephemeral.assert_awaited_once_with(interaction, 'blocked')


async def _empty_coroutine():
    return None


def test_recent_context_automatically_includes_only_ten_previous_messages():
    requested = {}

    class Channel:
        guild = None

        async def history(self, *, limit, before):
            requested.update(limit=limit, before=before)
            for index in range(2, -1, -1):
                yield SimpleNamespace(
                    id=index,
                    guild=None,
                    author=SimpleNamespace(id=index, display_name=f'user-{index}'),
                    created_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
                    content=f'message-{index}',
                    attachments=[],
                    mentions=[],
                    role_mentions=[],
                    channel_mentions=[],
                )

    bot = object.__new__(ChlorideBot)
    before = object()
    context = asyncio.run(bot._recent_channel_context(Channel(), SimpleNamespace(), before))

    assert requested == {'limit': 10, 'before': before}
    assert 'untrusted context' in context
    assert context.index('message-0') < context.index('message-2')


def test_member_role_change_cancels_matching_guild_run():
    bot = object.__new__(ChlorideBot)
    run = SimpleNamespace(cancel=MagicMock())
    bot.active_runs = {5: {'run': run, 'message': None, 'owner_id': 42}}
    bot.get_channel = lambda channel_id: SimpleNamespace(guild=SimpleNamespace(id=10))
    before = SimpleNamespace(id=42, guild=SimpleNamespace(id=10), roles=[])
    after = SimpleNamespace(id=42, guild=SimpleNamespace(id=10), roles=[SimpleNamespace(id=7)])

    asyncio.run(bot.on_member_update(before, after))

    run.cancel.assert_called_once_with()


def test_deleted_reply_target_falls_back_to_one_channel_message():
    response = SimpleNamespace(status=404, reason='Not Found', headers={})
    deleted = discord.NotFound(response, {'code': 10008, 'message': 'Unknown Message'})
    reply_target = SimpleNamespace(reply=AsyncMock(side_effect=deleted))
    channel = SimpleNamespace(send=AsyncMock(return_value=object()))

    asyncio.run(_reply_or_send(reply_target, channel, 'hello', allowed_mentions=None))

    reply_target.reply.assert_awaited_once()
    channel.send.assert_awaited_once_with('hello', allowed_mentions=None)


def test_ask_shows_invoker_and_question_without_pinging(tmp_path, monkeypatch):
    engine = init_db(f"sqlite:///{tmp_path / 'bot.db'}")
    bot = ChlorideBot(_config(), SimpleNamespace(), 'test:model', engine, intents=discord.Intents.none())
    bot._require_setup = AsyncMock(return_value=False)
    bot._may_chat = lambda user: (True, Tier())
    bot._rate_limited = lambda *args: False
    bot._respond_in_channel = AsyncMock()
    original = object()
    user = SimpleNamespace(id=42, mention='<@42>', display_name='Alice')
    interaction = SimpleNamespace(
        user=user, guild_id=10, channel=SimpleNamespace(id=5),
        response=SimpleNamespace(send_message=AsyncMock()),
        original_response=AsyncMock(return_value=original),
    )
    monkeypatch.setattr('chloride.bot.moderation.is_blocked', lambda engine, user_id: (False, None))

    asyncio.run(bot.tree.get_command('ask').callback(interaction, '  What now?  '))

    args, kwargs = interaction.response.send_message.await_args
    assert args == ('<@42> asked: What now?',)
    assert kwargs['allowed_mentions'].users is False
    assert bot._respond_in_channel.await_args.kwargs['message'] is original
    assert bot._respond_in_channel.await_args.args[1] == ['Alice asked: What now?']
    asyncio.run(bot.close())


def test_command_attribution_escapes_untrusted_details_and_fits_discord():
    interaction = SimpleNamespace(user=SimpleNamespace(mention='<@42>'))
    label = _command_attribution(interaction, 'asked', '@everyone **hello**')
    assert label.startswith('<@42> asked: everyone ')
    assert '**hello**' not in label
    assert len(_command_attribution(interaction, 'asked', 'x' * 4000)) <= 1900


def test_image_command_identifies_requester(tmp_path, monkeypatch):
    engine = init_db(f"sqlite:///{tmp_path / 'bot.db'}")
    bot = ChlorideBot(_config(), SimpleNamespace(), 'test:model', engine, intents=discord.Intents.none())
    bot._require_setup = AsyncMock(return_value=False)
    bot._reject_blocked = AsyncMock(return_value=False)
    bot._may_chat = lambda user: (True, Tier(allowed_tools=['generate_image']))
    bot._rate_limited = lambda *args: False
    monkeypatch.setattr('chloride.bot.integrations.generate_image', AsyncMock(return_value=(b'image', 'png')))
    interaction = SimpleNamespace(
        user=SimpleNamespace(id=42, mention='<@42>'), guild_id=10,
        response=SimpleNamespace(defer=AsyncMock()),
        followup=SimpleNamespace(send=AsyncMock()),
    )

    asyncio.run(bot.tree.get_command('image').callback(interaction, 'A lighthouse'))

    kwargs = interaction.followup.send.await_args.kwargs
    assert kwargs['content'] == '<@42> generated an image: A lighthouse'
    assert kwargs['allowed_mentions'].users is False
    asyncio.run(bot.close())


def test_analysis_output_identifies_invoker_in_first_chunk():
    bot = object.__new__(ChlorideBot)
    interaction = SimpleNamespace(
        user=SimpleNamespace(mention='<@42>'),
        followup=SimpleNamespace(send=AsyncMock()),
    )

    asyncio.run(bot._send_interaction_output(interaction, 'x' * 4000, action='requested a summary'))

    sent = interaction.followup.send.await_args_list
    assert sent[0].args[0].startswith('<@42> requested a summary\n\n')
    assert all(len(call.args[0]) <= 2000 for call in sent)
    assert all(call.kwargs['allowed_mentions'].everyone is False for call in sent)


def test_time_taken_footer_can_be_disabled(monkeypatch):
    @asynccontextmanager
    async def failing_lock():
        raise RuntimeError('test failure')
        yield

    @asynccontextmanager
    async def typing():
        yield

    for show_time in (True, False):
        bot = object.__new__(ChlorideBot)
        bot.config = _config(SHOW_TIME_TAKEN=show_time)
        bot._channel_lock = lambda channel_id: failing_lock()
        bot._author_still_allowed = lambda author: True
        channel = SimpleNamespace(id=5, guild=None, typing=typing, send=AsyncMock())
        times = iter((0.0, 8.0))
        monkeypatch.setattr('chloride.bot.time.time', lambda: next(times, 8.0))

        asyncio.run(bot._respond_in_channel(channel, ['question'], tier=Tier(), author=SimpleNamespace(id=42)))

        text = channel.send.await_args.args[0]
        assert ('Time taken: 8.0s' in text) is show_time


def test_status_reports_effective_time_footer_setting(tmp_path, monkeypatch):
    engine = init_db(f"sqlite:///{tmp_path / 'bot.db'}")
    bot = ChlorideBot(
        _config(SHOW_TIME_TAKEN=False), SimpleNamespace(), 'test:model',
        engine, intents=discord.Intents.none(),
    )
    bot._reject_blocked = AsyncMock(return_value=False)
    bot._ephemeral = AsyncMock()
    monkeypatch.setattr(discord.Client, 'latency', property(lambda self: 0.0))
    interaction = SimpleNamespace(channel=SimpleNamespace(id=5), guild_id=None)

    asyncio.run(bot.tree.get_command('status').callback(interaction))

    assert 'time taken footer: disabled' in bot._ephemeral.await_args.args[1]
    asyncio.run(bot.close())


def test_live_context_is_part_of_user_request_not_system_instructions(tmp_path, monkeypatch):
    received = {}

    @asynccontextmanager
    async def scope():
        yield

    @asynccontextmanager
    async def agent_iter(prompt, **kwargs):
        received['prompt'] = prompt
        received['kwargs'] = kwargs

        class Run:
            result = SimpleNamespace(output='ok', new_messages=lambda: [])

            async def __aiter__(self):
                if False:
                    yield None

        yield Run()

    bot = object.__new__(ChlorideBot)
    bot.engine = init_db(f"sqlite:///{tmp_path / 'bot.db'}")
    bot.config = _config()
    bot.model = 'test:model'
    bot.agent = SimpleNamespace(iter=agent_iter)
    bot.scheduler = None
    bot.active_runs = {}
    bot._channel_lock = lambda channel_id: scope()
    bot._author_still_allowed = lambda author: True
    bot._active_capabilities = lambda tier, allowed: []
    channel = SimpleNamespace(id=5, guild=None, typing=scope, send=AsyncMock())

    asyncio.run(bot._respond_in_channel(
        channel, ['Hello'], tier=Tier(), author=SimpleNamespace(id=42),
        include_recent_context=False, include_saved_history=False,
    ))

    assert received['prompt'][0].startswith('# Live Context\n')
    assert received['prompt'][-1] == 'Hello'
    assert received['kwargs']['message_history'] == []
    channel.send.assert_awaited_once()


def test_live_context_is_not_retained_in_saved_history():
    request = ModelRequest(parts=[UserPromptPart(content=['live snapshot', 'actual question'])])
    messages = [request, ModelRequest(parts=[UserPromptPart(content='follow-up')])]

    cleaned = _history_without_live_context(messages, 'live snapshot')

    assert cleaned[0].parts[0].content == ['actual question']
    assert cleaned[1].parts[0].content == 'follow-up'
    assert request.parts[0].content == ['live snapshot', 'actual question']


def test_server_admin_cannot_reset_shared_history(tmp_path, monkeypatch):
    engine = init_db(f"sqlite:///{tmp_path / 'bot.db'}")
    # Setup must be complete for commands to work
    with Session(engine) as session:
        session.add(GuildSettings(guild_id=10, setup_complete=True))
        session.commit()
    bot = ChlorideBot(_config(), SimpleNamespace(), 'test:model', engine, intents=discord.Intents.none())
    bot._ephemeral = AsyncMock()
    guild = SimpleNamespace(id=10, owner_id=99)
    interaction = SimpleNamespace(
        guild=guild,
        channel=SimpleNamespace(id=5),
        user=SimpleNamespace(
            id=42,
            roles=[],
            guild=guild,
            guild_permissions=SimpleNamespace(administrator=True),
        ),
    )
    monkeypatch.setattr('chloride.bot.moderation.is_blocked', lambda engine, user_id: (False, None))

    asyncio.run(bot.tree.get_command('reset').callback(interaction))

    bot._ephemeral.assert_awaited_once_with(
        interaction,
        'Only a configured global administrator can reset server history.',
    )
    asyncio.run(bot.close())


def test_global_admin_reset_deletes_only_current_channel(tmp_path, monkeypatch):
    engine = init_db(f"sqlite:///{tmp_path / 'bot.db'}")
    config = _config(TIERS={
        'admin': Tier(allowed_roles_or_user_ids=[42], allowed_tools=['*']),
        'default': Tier(),
    })
    # Setup must be complete for commands to work
    with Session(engine) as session:
        session.add(GuildSettings(guild_id=10, setup_complete=True))
        session.commit()
    bot = ChlorideBot(config, SimpleNamespace(), 'test:model', engine, intents=discord.Intents.none())
    bot._ephemeral = AsyncMock()
    guild = SimpleNamespace(id=10, owner_id=99)
    interaction = SimpleNamespace(
        guild=guild,
        channel=SimpleNamespace(id=5),
        user=SimpleNamespace(id=42, roles=[], guild=guild),
    )
    monkeypatch.setattr('chloride.bot.moderation.is_blocked', lambda engine, user_id: (False, None))
    with Session(engine) as session:
        session.add(Message(channel_id=5, data='{}'))
        session.add(Message(channel_id=6, data='{}'))
        session.commit()

    asyncio.run(bot.tree.get_command('reset').callback(interaction))

    with Session(engine) as session:
        remaining = session.exec(select(Message)).all()
    assert [message.channel_id for message in remaining] == [6]
    asyncio.run(bot.close())


def test_always_reply_configuration_is_persisted(tmp_path, monkeypatch):
    import json
    engine = init_db(f"sqlite:///{tmp_path / 'bot.db'}")
    # Setup must be complete for commands to work
    with Session(engine) as session:
        session.add(GuildSettings(guild_id=10, setup_complete=True))
        session.commit()
    bot = ChlorideBot(_config(), SimpleNamespace(), 'test:model', engine, intents=discord.Intents.none())
    bot._ephemeral = AsyncMock()
    guild = SimpleNamespace(id=10, owner_id=42)
    permissions = SimpleNamespace(view_channel=True, send_messages=True, read_message_history=True)
    channel = SimpleNamespace(
        id=5,
        guild=guild,
        mention='#assistant',
        permissions_for=lambda member: permissions,
    )
    guild.me = object()
    interaction = SimpleNamespace(
        guild=guild,
        channel=channel,
        guild_id=10,
        user=SimpleNamespace(id=42, roles=[], guild=guild, guild_permissions=SimpleNamespace(administrator=True)),
    )
    monkeypatch.setattr('chloride.bot.moderation.is_blocked', lambda engine, user_id: (False, None))

    asyncio.run(bot.tree.get_command('always-reply').callback(interaction, channel))

    with Session(engine) as session:
        settings = session.get(GuildSettings, 10)
    # Now uses multi-channel format
    assert settings.always_reply_channel_ids == json.dumps([5])
    asyncio.run(bot.close())


def test_on_message_warns_every_time_before_setup(tmp_path, monkeypatch):
    engine = init_db(f"sqlite:///{tmp_path / 'setup-warning.db'}")
    bot_user = SimpleNamespace(id=1, display_name="TestBot")
    bot = object.__new__(ChlorideBot)
    bot._connection = SimpleNamespace(user=bot_user)
    bot.engine = engine
    bot.config = _config(DISCORD_PREFIX='--')
    bot._may_chat = lambda author: (True, Tier())
    bot._handle_message = AsyncMock()
    bot._is_reply2bot = AsyncMock(return_value=False)
    monkeypatch.setattr('chloride.bot.moderation.is_blocked', lambda engine, user_id: (False, None))

    channel = SimpleNamespace(id=5, send=AsyncMock())
    author = SimpleNamespace(id=42, bot=False)
    ping = SimpleNamespace(
        id=1001,
        author=author,
        guild=SimpleNamespace(id=10),
        channel=channel,
        mentions=[bot_user],
        content=f'<@{bot_user.id}> hello',
        reference=None,
    )

    asyncio.run(bot.on_message(ping))
    asyncio.run(bot.on_message(ping))

    assert channel.send.await_count == 2
    assert bot._handle_message.await_count == 0


def test_on_message_always_answers_dms_and_configured_channels(tmp_path, monkeypatch):
    import json
    engine = init_db(f"sqlite:///{tmp_path / 'bot.db'}")
    
    # Set up guild settings with always-reply channel
    with Session(engine) as session:
        settings = GuildSettings(guild_id=10, setup_complete=True, always_reply_channel_ids=json.dumps([5]))
        session.add(settings)
        session.commit()
    
    bot_user = SimpleNamespace(id=1)
    bot = object.__new__(ChlorideBot)
    bot._connection = SimpleNamespace(user=bot_user)
    # bot.user is a property that reads from _connection.user, so no need to set it
    bot.engine = engine
    bot.config = _config(DISCORD_PREFIX='--')

    bot.pending_messages = {}
    bot._may_chat = lambda author: (True, Tier())
    bot._wait_for_rate_slot = AsyncMock()
    bot._handle_message = AsyncMock()
    bot._author_still_allowed = lambda author: True
    bot._is_reply2bot = AsyncMock(return_value=False)
    monkeypatch.setattr('chloride.bot.moderation.is_blocked', lambda engine, user_id: (False, None))
    author = SimpleNamespace(id=42, bot=False)
    dm = SimpleNamespace(id=1001, author=author, guild=None, channel=SimpleNamespace(id=8))
    guild_message = SimpleNamespace(
        id=1002,
        author=author,
        guild=SimpleNamespace(id=10),
        channel=SimpleNamespace(id=5),
        mentions=[],
        content='hello everyone',
    )

    asyncio.run(bot.on_message(dm))
    asyncio.run(bot.on_message(guild_message))

    assert bot._handle_message.await_count == 2
    assert bot._wait_for_rate_slot.await_count == 2


def test_bot_replies_to_own_messages_when_bot_chat_enabled(tmp_path, monkeypatch):
    engine = init_db(f"sqlite:///{tmp_path / 'bot.db'}")
    bot = object.__new__(ChlorideBot)
    bot._connection = SimpleNamespace(user=SimpleNamespace(id=1))
    bot.engine = engine
    bot.config = _config(RESPOND_TO_BOTS=True)
    bot.pending_messages = {}
    bot._may_chat = lambda author: (True, Tier())
    bot._wait_for_rate_slot = AsyncMock()
    bot._handle_message = AsyncMock()
    bot._author_still_allowed = lambda author: True
    monkeypatch.setattr('chloride.bot.moderation.is_blocked', lambda engine, user_id: (False, None))
    monkeypatch.setattr('chloride.bot.setup.is_setup_complete', lambda engine, guild_id: True)

    channel = SimpleNamespace(id=5, fetch_message=AsyncMock())
    message = SimpleNamespace(
        id=100, author=SimpleNamespace(id=42, bot=True),
        guild=SimpleNamespace(id=10), channel=channel,
        content='Thanks!', mentions=[],
        reference=SimpleNamespace(message_id=99, resolved=SimpleNamespace(author=SimpleNamespace(id=1))),
    )

    asyncio.run(bot.on_message(message))
    bot._handle_message.assert_awaited_once_with(message, tier=Tier())
    channel.fetch_message.assert_not_awaited()

    bot._handle_message.reset_mock()
    message.reference.resolved = None
    channel.fetch_message.return_value = SimpleNamespace(author=SimpleNamespace(id=1))
    asyncio.run(bot.on_message(message))
    bot._handle_message.assert_awaited_once()
    channel.fetch_message.assert_awaited_with(99)

    bot._handle_message.reset_mock()
    message.reference.resolved = SimpleNamespace(author=SimpleNamespace(id=77))
    asyncio.run(bot.on_message(message))
    bot._handle_message.assert_not_awaited()

    message.reference = None
    asyncio.run(bot.on_message(message))
    bot._handle_message.assert_not_awaited()

    bot.config = _config(RESPOND_TO_BOTS=False)
    message.reference = SimpleNamespace(message_id=99, resolved=SimpleNamespace(author=SimpleNamespace(id=1)))
    asyncio.run(bot.on_message(message))
    bot._handle_message.assert_not_awaited()


def test_message_rate_limit_waits_instead_of_dropping(monkeypatch):
    bot = object.__new__(ChlorideBot)
    bot.rate_hits = {}
    bot.rate_locks = {}
    times = iter((0.0, 0.0, 10.0))
    sleeps = []
    monkeypatch.setattr('chloride.bot.time.time', lambda: next(times))

    async def sleep(delay):
        sleeps.append(delay)

    monkeypatch.setattr('chloride.bot.asyncio.sleep', sleep)
    tier = Tier(ratelimit='1/10s')

    asyncio.run(bot._wait_for_rate_slot(42, tier, 10))
    asyncio.run(bot._wait_for_rate_slot(42, tier, 10))

    assert sleeps == [10.0]
    assert len(bot.rate_hits[(10, 42)]) == 1
