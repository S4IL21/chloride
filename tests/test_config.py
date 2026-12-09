from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from chloride.config import Config, Tier, TOOL_GROUPS, load_config, parse_limit


def test_parse_limit_accepts_supported_units():
    assert parse_limit("6/m") == (6, 60)
    assert parse_limit("10 per 30s") == (10, 30)


@pytest.mark.parametrize("value", ["0/m", "-1/m", "1/0s", "invalid"])
def test_parse_limit_rejects_invalid_values(value):
    with pytest.raises(ValueError):
        parse_limit(value)


def test_config_rejects_unknown_fields():
    with pytest.raises(ValidationError):
        Config(AI_MODEL_NAME="test:model", misspelled_setting=True)


def test_tier_lists_are_not_shared():
    first = Tier()
    second = Tier()
    first.allowed_tools.append("read_memory")
    assert second.allowed_tools == []


def test_tiers_have_no_rate_limit_by_default():
    assert Tier().ratelimit is None
    assert Tier().parsed_ratelimit() is None


def test_load_config_restricts_extra_context_to_workspace(tmp_path: Path):
    config_path = tmp_path / "config.yaml"
    config_path.write_text(yaml.safe_dump({
        "AI_MODEL_NAME": "test:model",
        "AI_EXTRA_CONTEXT_PATH": "../outside.md",
    }))

    with pytest.raises(ValueError, match="inside the workspace"):
        load_config(config_path)


def test_load_config_accepts_existing_workspace_context(tmp_path: Path):
    (tmp_path / "context.md.j2").write_text("hello")
    config_path = tmp_path / "config.yaml"
    config_path.write_text(yaml.safe_dump({
        "AI_MODEL_NAME": "test:model",
        "AI_EXTRA_CONTEXT_PATH": "context.md.j2",
    }))

    assert load_config(config_path).AI_MODEL_NAME == "test:model"


def test_load_config_disables_time_footer_from_yaml(tmp_path: Path):
    config_path = tmp_path / 'config.yaml'
    config_path.write_text('AI_MODEL_NAME: test:model\nAI_EXTRA_CONTEXT_PATH: ""\nSHOW_TIME_TAKEN: false\n')

    assert load_config(config_path).SHOW_TIME_TAKEN is False


def test_conversation_catchup_tool_is_removed():
    assert all('conversation_catchup' not in tools for tools in TOOL_GROUPS.values())
    assert 'generate_image' in TOOL_GROUPS['media']
    assert 'edit_image' in TOOL_GROUPS['media']


def test_standard_discord_group_includes_permission_filtered_search():
    tier = Tier(allowed_tools=['@discord'])

    assert tier.can_use_tool('get_user_info')
    assert tier.can_use_tool('search_discord')


def test_reminder_group_contains_only_safe_personal_reminder_tools():
    assert TOOL_GROUPS['reminders'] == [
        'add_reminder', 'list_reminders', 'edit_reminder', 'remove_reminder',
    ]
    tier = Tier(allowed_tools=['@reminders'])

    assert tier.can_use_tool('add_reminder')
    assert not tier.can_use_tool('set_automation')
    assert not tier.can_use_tool('run_code')


def test_permanent_memory_tools_require_new_admin_group():
    legacy_tier = Tier(allowed_tools=['@memory'])
    admin_tier = Tier(allowed_tools=['@memory:admin'])

    assert not legacy_tier.can_use_tool('read_memory')
    assert not legacy_tier.can_use_tool('write_memory')
    assert admin_tier.can_use_tool('read_memory')
    assert admin_tier.can_use_tool('write_memory')
    assert all('server_' not in tool for tool in TOOL_GROUPS['memory:admin'])
