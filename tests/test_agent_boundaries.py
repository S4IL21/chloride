import asyncio
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from chloride import agent as agent_module
from chloride.config import Tier


def test_memory_tools_modify_configured_extra_context(tmp_path: Path):
    memory = tmp_path / 'config.md.j2'
    memory.write_text('Bot name: Chloride\n')
    ctx = SimpleNamespace(deps=SimpleNamespace(
        config=SimpleNamespace(AI_EXTRA_CONTEXT_PATH=str(memory)),
    ))

    asyncio.run(agent_module.write_memory(ctx, 'Preferred color: green'))
    asyncio.run(agent_module.write_memory(ctx, 'lime', old_text='green'))

    assert asyncio.run(agent_module.read_memory(ctx)) == 'Bot name: Chloride\n\nPreferred color: lime\n'
    assert asyncio.run(agent_module.search_memory(ctx, 'COLOR')) == '3: Preferred color: lime'

    asyncio.run(agent_module.delete_memory(ctx, 'Preferred color: lime'))
    assert 'Preferred color' not in memory.read_text()


def test_live_time_changes_user_context_not_system_instructions(monkeypatch):
    instructions = [item.instruction for item in agent_module.agent._instructions]
    assert instructions == [agent_module.system_prompt]

    deps = agent_module.Deps(model='test:model')
    times = iter((datetime(2026, 1, 1, tzinfo=timezone.utc), datetime(2026, 1, 2, tzinfo=timezone.utc)))
    monkeypatch.setattr(agent_module.utils, 'now', lambda: next(times))

    first = asyncio.run(agent_module.live_context(deps))
    second = asyncio.run(agent_module.live_context(deps))

    assert '2026-01-01' in first
    assert '2026-01-02' in second
    assert first != second


def test_memory_update_rejects_invalid_jinja_without_changing_file(tmp_path: Path):
    memory = tmp_path / 'config.md.j2'
    memory.write_text('Safe instructions')
    ctx = SimpleNamespace(deps=SimpleNamespace(
        config=SimpleNamespace(AI_EXTRA_CONTEXT_PATH=str(memory)),
    ))

    with pytest.raises(Exception):
        asyncio.run(agent_module.write_memory(ctx, '{% if broken %}'))

    assert memory.read_text() == 'Safe instructions'


def test_local_analysis_rejects_files_outside_allowed_roots(tmp_path: Path, monkeypatch):
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    outside = tmp_path / "secret.txt"
    outside.write_text("secret")
    monkeypatch.setattr(agent_module, "ANALYSIS_SOURCES", (allowed.resolve(),))

    with pytest.raises(ValueError, match="inside"):
        agent_module._safe_analysis_path(str(outside))


def test_local_analysis_accepts_bounded_file_in_allowed_root(tmp_path: Path, monkeypatch):
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    source = allowed / "document.txt"
    source.write_text("safe")
    monkeypatch.setattr(agent_module, "ANALYSIS_SOURCES", (allowed.resolve(),))

    assert agent_module._safe_analysis_path(str(source)) == source.resolve()


def test_remote_analysis_rejects_loopback_url():
    with pytest.raises(ValueError, match="Private, local"):
        asyncio.run(agent_module._validate_public_url("http://127.0.0.1/private"))


def test_pdf_mimetype_is_recognized_as_document():
    assert agent_module.FileType.from_mimetype('application/pdf; charset=binary') == agent_module.FileType.DOCUMENT


def _guild_context(*, context_guild_id=10, administrator=True, tier=None):
    permissions = SimpleNamespace(administrator=administrator)
    member = SimpleNamespace(id=42, guild_permissions=permissions, roles=[])
    guild = SimpleNamespace(
        id=10,
        owner_id=99,
        get_member=lambda member_id: member if member_id == member.id else None,
    )
    channel = SimpleNamespace(guild=guild)
    client = SimpleNamespace(get_guild=lambda guild_id: guild if guild_id == guild.id else None)
    return SimpleNamespace(deps=SimpleNamespace(
        guild_id=context_guild_id,
        author_id=member.id,
        message=None,
        channel=channel,
        bot=client,
        client=client,
        tier=tier or Tier(),
        allow_guild_admin_tools=True,
    ))


def test_server_admin_only_inherits_channel_management_tools():
    ctx = _guild_context()

    assert asyncio.run(agent_module.denial_reason(ctx, 'create_guild_channel')) is None
    assert asyncio.run(agent_module.denial_reason(ctx, 'run_code')) is not None
    assert asyncio.run(agent_module.denial_reason(ctx, 'ban_user')) is not None


def test_server_admin_grant_is_bound_to_the_active_guild():
    ctx = _guild_context(context_guild_id=11)

    reason = asyncio.run(agent_module.denial_reason(ctx, 'delete_guild_channel'))

    assert reason is not None


def test_tool_access_fails_closed_without_a_tier():
    ctx = _guild_context()
    ctx.deps.tier = None

    assert asyncio.run(agent_module.denial_reason(ctx, 'read_memory')) is not None


def test_untrusted_context_cannot_inherit_server_admin_tools():
    ctx = _guild_context()
    ctx.deps.allow_guild_admin_tools = False

    assert asyncio.run(agent_module.denial_reason(ctx, 'create_guild_channel')) is not None


def test_public_network_backend_connects_to_validated_address(monkeypatch):
    resolve = AsyncMock(return_value=['93.184.216.34'])
    connect = AsyncMock(return_value=object())
    monkeypatch.setattr(agent_module, '_public_addresses', resolve)
    monkeypatch.setattr(agent_module.httpcore.AnyIOBackend, 'connect_tcp', connect)

    asyncio.run(agent_module._PublicNetworkBackend().connect_tcp('example.com', 443))

    resolve.assert_awaited_once_with('example.com', 443)
    connect.assert_awaited_once_with('93.184.216.34', 443, None, None, None)


def test_member_channel_access_requires_visibility_and_history():
    member = object()
    channel = SimpleNamespace(permissions_for=lambda _: SimpleNamespace(
        view_channel=True,
        read_message_history=False,
        send_messages=True,
    ))

    assert agent_module._member_can_access_channel(channel, member) is False
    assert agent_module._member_can_access_channel(channel, member, send=True) is True


def test_tool_authorization_refreshes_stale_tier(monkeypatch):
    ctx = _guild_context(tier=Tier(allowed_tools=['run_code']))
    ctx.deps.config = SimpleNamespace(resolve_tier=lambda user_id, roles: Tier())
    ctx.deps.client.engine = object()
    monkeypatch.setattr(agent_module.moderation, 'is_blocked', lambda engine, user_id: (False, None))

    assert asyncio.run(agent_module.denial_reason(ctx, 'run_code')) is not None
    assert ctx.deps.tier.can_use_tool('run_code') is True


def test_tool_authorization_rechecks_block_status(monkeypatch):
    ctx = _guild_context(tier=Tier(allowed_tools=['run_code']))
    ctx.deps.client.engine = object()
    monkeypatch.setattr(agent_module.moderation, 'is_blocked', lambda engine, user_id: (True, 'blocked'))

    assert asyncio.run(agent_module.denial_reason(ctx, 'run_code')) == 'The invoking user is blocked.'


def test_tool_refresh_cannot_widen_restricted_request(monkeypatch):
    ctx = _guild_context(tier=Tier(allowed_tools=['read_memory']))
    ctx.deps.config = SimpleNamespace(resolve_tier=lambda user_id, roles: Tier(allowed_tools=['*']))
    ctx.deps.tool_allowlist = frozenset({'read_memory'})
    ctx.deps.client.engine = object()
    monkeypatch.setattr(agent_module.moderation, 'is_blocked', lambda engine, user_id: (False, None))

    assert asyncio.run(agent_module.denial_reason(ctx, 'read_memory')) is None
    assert asyncio.run(agent_module.denial_reason(ctx, 'run_code')) is not None


def test_tool_refresh_cannot_widen_original_tier(monkeypatch):
    ctx = _guild_context(tier=Tier(allowed_tools=['read_memory']))
    ctx.deps.config = SimpleNamespace(resolve_tier=lambda user_id, roles: Tier(allowed_tools=['*']))
    ctx.deps.client.engine = object()
    monkeypatch.setattr(agent_module.moderation, 'is_blocked', lambda engine, user_id: (False, None))

    assert asyncio.run(agent_module.denial_reason(ctx, 'run_code')) is not None


def test_isolated_run_cannot_call_memory_tools(monkeypatch):
    ctx = _guild_context(tier=Tier(allowed_tools=['@memory:admin']))
    ctx.deps.allow_memory_tools = False
    ctx.deps.client.engine = object()
    monkeypatch.setattr(agent_module.moderation, 'is_blocked', lambda engine, user_id: (False, None))

    assert asyncio.run(agent_module.denial_reason(ctx, 'read_memory')) is not None
    assert asyncio.run(agent_module.denial_reason(ctx, 'write_memory')) is not None


def test_get_user_info_can_resolve_another_member_in_active_guild():
    target = SimpleNamespace(
        id=77,
        name='target',
        discriminator='0',
        global_name='Target',
        bot=False,
        system=False,
        created_at=agent_module.datetime(2026, 1, 1),
        mention='<@77>',
        display_name='Target',
        avatar=None,
        banner=None,
        accent_color=None,
        nick=None,
        joined_at=None,
        premium_since=None,
        roles=[],
    )
    guild = SimpleNamespace(id=10, get_member=lambda user_id: target if user_id == 77 else None)
    ctx = SimpleNamespace(deps=SimpleNamespace(
        author_id=42,
        guild_id=10,
        channel=SimpleNamespace(guild=guild),
        message=None,
    ))

    result = asyncio.run(agent_module.get_user_info(ctx, 77))

    assert result.id == 77
    assert result.display_name == 'Target'


def test_get_user_info_can_resolve_another_user_from_dm():
    target = SimpleNamespace(
        id=77,
        name='target',
        discriminator='0',
        global_name='Target',
        bot=False,
        system=False,
        created_at=agent_module.datetime(2026, 1, 1),
        mention='<@77>',
        display_name='Target',
        avatar=None,
        banner=None,
        accent_color=None,
    )
    client = SimpleNamespace(
        get_user=lambda user_id: None,
        fetch_user=AsyncMock(return_value=target),
    )
    ctx = SimpleNamespace(deps=SimpleNamespace(
        author_id=42,
        guild_id=None,
        channel=SimpleNamespace(guild=None),
        message=None,
        client=client,
    ))

    result = asyncio.run(agent_module.get_user_info(ctx, 77))

    assert result.id == 77
    assert result.display_name == 'Target'
    client.fetch_user.assert_awaited_once_with(77)


def test_search_discord_filters_channels_the_user_cannot_read(monkeypatch):
    visible_channel = SimpleNamespace(id=11)
    hidden_channel = SimpleNamespace(id=12)
    member = SimpleNamespace(id=42)
    guild = SimpleNamespace(id=10)
    response = {
        'messages': [
            [{'id': '1', 'channel_id': '11'}],
            [{'id': '2', 'channel_id': '12'}],
        ],
        'total_results': 200,
    }
    client = SimpleNamespace(http=SimpleNamespace(request=AsyncMock(return_value=response)))
    ctx = SimpleNamespace(deps=SimpleNamespace(
        author_id=42,
        guild_id=10,
        channel=SimpleNamespace(guild=guild),
        message=None,
        client=client,
    ))
    monkeypatch.setattr(agent_module, '_active_guild_member', AsyncMock(return_value=member))
    monkeypatch.setattr(
        agent_module,
        '_guild_message_channel',
        lambda active_guild, channel_id: {11: visible_channel, 12: hidden_channel}.get(channel_id),
    )
    monkeypatch.setattr(
        agent_module,
        '_member_can_access_channel',
        lambda channel, active_member: channel.id == 11,
    )

    result = asyncio.run(agent_module.search_discord(ctx, agent_module.SearchParams()))

    assert result == {'messages': [[{'id': '1', 'channel_id': '11'}]], 'total_results': 1}


def test_search_discord_rejects_explicit_hidden_channel(monkeypatch):
    hidden_channel = SimpleNamespace(id=12)
    member = SimpleNamespace(id=42)
    guild = SimpleNamespace(id=10)
    client = SimpleNamespace(http=SimpleNamespace(request=AsyncMock()))
    ctx = SimpleNamespace(deps=SimpleNamespace(
        author_id=42,
        guild_id=10,
        channel=SimpleNamespace(guild=guild),
        message=None,
        client=client,
    ))
    monkeypatch.setattr(agent_module, '_active_guild_member', AsyncMock(return_value=member))
    monkeypatch.setattr(agent_module, '_guild_message_channel', lambda active_guild, channel_id: hidden_channel)
    monkeypatch.setattr(agent_module, '_member_can_access_channel', lambda channel, active_member: False)

    result = asyncio.run(agent_module.search_discord(
        ctx,
        agent_module.SearchParams(channel_id='12'),
    ))

    assert result == {'error': 'You do not have permission to search the requested channel.'}
    client.http.request.assert_not_awaited()


def test_agent_channel_audit_reason_always_identifies_requester():
    ctx = SimpleNamespace(deps=SimpleNamespace(author_id=42))

    reason = agent_module._channel_audit_reason(ctx, 'routine cleanup')

    assert reason == 'Requested through Chloride by user 42: routine cleanup'
    assert len(agent_module._channel_audit_reason(ctx, 'x' * 1000)) <= 512
