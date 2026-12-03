import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

from chloride import agent as agent_module, reminders
from chloride.config import Tier


def _bot(*, channel_guild_id=10, tier=None):
    guild = SimpleNamespace(id=10)
    member = SimpleNamespace(id=42, name='admin', roles=[])
    guild.get_member = lambda user_id: member if user_id == member.id else None
    channel = SimpleNamespace(
        id=5,
        guild=SimpleNamespace(id=channel_guild_id),
        permissions_for=lambda _: SimpleNamespace(
            view_channel=True,
            send_messages=True,
            send_messages_in_threads=True,
        ),
    )
    bot = SimpleNamespace(
        engine=object(),
        get_channel=lambda channel_id: channel if channel_id == channel.id else None,
        get_guild=lambda guild_id: guild if guild_id == guild.id else None,
        get_user=lambda user_id: member if user_id == member.id else None,
        fetch_user=AsyncMock(return_value=member),
        _respond_in_channel=AsyncMock(),
        _may_chat=lambda user: (True, tier or Tier()),
        _role_ids=lambda user: [],
        config=SimpleNamespace(resolve_tier=lambda user_id, role_ids: tier or Tier()),
    )
    return bot


def test_prompt_automation_cannot_cross_guilds(monkeypatch):
    bot = _bot(channel_guild_id=20)
    monkeypatch.setattr(reminders.moderation, 'is_blocked', lambda engine, user_id: (False, None))

    asyncio.run(reminders.fire_automation('test', bot, 'prompt', 'hello', 5, 42, 10, ()))

    bot._respond_in_channel.assert_not_awaited()


def test_code_automation_rechecks_current_permissions(monkeypatch):
    bot = _bot(tier=Tier(allowed_tools=['set_automation']))
    run_code = AsyncMock()
    monkeypatch.setattr(reminders.moderation, 'is_blocked', lambda engine, user_id: (False, None))
    monkeypatch.setattr(reminders.utils, 'run_code', run_code)

    asyncio.run(reminders.fire_automation('test', bot, 'code', 'return 1', 5, 42, 10, ()))

    run_code.assert_not_awaited()


def test_prompt_automation_rechecks_current_permissions(monkeypatch):
    bot = _bot(tier=Tier())
    monkeypatch.setattr(reminders.moderation, 'is_blocked', lambda engine, user_id: (False, None))

    asyncio.run(reminders.fire_automation('test', bot, 'prompt', 'hello', 5, 42, 10, ()))

    bot._respond_in_channel.assert_not_awaited()


def test_prompt_automation_rechecks_destination_access(monkeypatch):
    bot = _bot(tier=Tier(allowed_tools=['set_automation']))
    channel = bot.get_channel(5)
    channel.permissions_for = lambda _: SimpleNamespace(
        view_channel=False,
        send_messages=True,
        send_messages_in_threads=True,
    )
    monkeypatch.setattr(reminders.moderation, 'is_blocked', lambda engine, user_id: (False, None))

    asyncio.run(reminders.fire_automation('test', bot, 'prompt', 'hello', 5, 42, 10, ()))

    bot._respond_in_channel.assert_not_awaited()


def test_prompt_automation_runs_without_ambient_context(monkeypatch):
    bot = _bot(tier=Tier(allowed_tools=['set_automation']))
    monkeypatch.setattr(reminders.moderation, 'is_blocked', lambda engine, user_id: (False, None))

    asyncio.run(reminders.fire_automation('test', bot, 'prompt', 'hello', 5, 42, 10, ()))

    kwargs = bot._respond_in_channel.await_args.kwargs
    assert kwargs['allow_capabilities'] is False
    assert kwargs['include_recent_context'] is False
    assert kwargs['include_saved_history'] is False


def test_event_automation_requires_a_guild_context():
    ctx = SimpleNamespace(deps=SimpleNamespace(
        author_id=42,
        channel=SimpleNamespace(id=5, guild=None),
        message=None,
        guild_id=None,
        scheduler=SimpleNamespace(),
        client=SimpleNamespace(),
    ))

    result = asyncio.run(agent_module.set_automation(ctx, 'test', 'prompt', 'hello', event='member_join'))

    assert result == 'Event automations must be created from a server channel.'


def test_personal_reminders_are_created_for_the_invoking_user():
    scheduler = SimpleNamespace(add=lambda *args, **kwargs: 'lunch')
    ctx = SimpleNamespace(deps=SimpleNamespace(
        author_id=42,
        guild_id=None,
        channel=SimpleNamespace(id=5, guild=None),
        message=None,
        scheduler=scheduler,
    ))
    at = agent_module.datetime(2026, 2, 1, 12, 0)

    result = asyncio.run(agent_module.add_reminder(ctx, 'lunch', 'Eat lunch', at))

    assert result == "Reminder 'lunch' scheduled for 2026-02-01 12:00:00."


def test_personal_reminders_cannot_remove_another_users_job():
    scheduler = SimpleNamespace(cancel=lambda name, author_id: False)
    ctx = SimpleNamespace(deps=SimpleNamespace(author_id=42, scheduler=scheduler))

    result = asyncio.run(agent_module.remove_reminder(ctx, 'someone-elses-reminder'))

    assert result == 'That reminder was not found or does not belong to you.'
