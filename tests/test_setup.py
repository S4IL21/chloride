"""Tests for the per-server setup and settings system."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord

from sqlmodel import Session

from chloride.history import GuildSettings, init_db
from chloride.setup import (
    DEFAULTS,
    EveryoneButton,
    NextButton,
    PublicRoleSelect,
    SetupWizard,
    SettingsView,
    get_guild_settings,
    is_always_reply_channel,
    is_setup_complete,
)


def _mock_guild(guild_id: int = 123456789):
    guild = MagicMock()
    guild.id = guild_id
    guild.roles = []
    guild.get_role = MagicMock(return_value=None)
    guild.get_channel = MagicMock(return_value=None)
    return guild


def _mock_user(user_id: int = 987654321):
    user = MagicMock()
    user.id = user_id
    return user


def test_defaults_has_expected_keys():
    """Verify all expected default settings are present."""
    expected_keys = {
        'public_role_id',
        'always_reply_channel_ids',
        'log_channel_id',
        'welcome_channel_id',
        'welcome_message',
        'goodbye_message',
    }
    assert set(DEFAULTS.keys()) == expected_keys


def test_setup_complete_is_false_until_saved(tmp_path):
    engine = init_db(f"sqlite:///{tmp_path / 'setup.db'}")

    assert is_setup_complete(engine, 123456789) is False

    with Session(engine) as session:
        session.add(GuildSettings(guild_id=123456789, setup_complete=True))
        session.commit()

    assert is_setup_complete(engine, 123456789) is True


def test_get_guild_settings_creates_defaults(tmp_path):
    """get_guild_settings should return defaults for a new guild."""
    engine = init_db(f"sqlite:///{tmp_path / 'test.db'}")
    
    settings = get_guild_settings(engine, 123456789)
    
    assert settings.guild_id == 123456789
    assert settings.public_role_id is None
    assert settings.always_reply_channel_ids is None


def test_get_guild_settings_returns_existing(tmp_path):
    """get_guild_settings should return existing settings."""
    engine = init_db(f"sqlite:///{tmp_path / 'test.db'}")
    
    # Create settings
    with Session(engine) as session:
        settings = GuildSettings(guild_id=123456789, log_channel_id=999)
        session.add(settings)
        session.commit()
    
    # Retrieve
    settings = get_guild_settings(engine, 123456789)
    
    assert settings.log_channel_id == 999


def test_is_always_reply_channel_no_channels(tmp_path):
    """is_always_reply_channel should return False when no channels set."""
    engine = init_db(f"sqlite:///{tmp_path / 'test.db'}")
    
    assert is_always_reply_channel(engine, 123456789, 111111111) is False


def test_is_always_reply_channel_with_channels(tmp_path):
    """is_always_reply_channel should return True for configured channels."""
    engine = init_db(f"sqlite:///{tmp_path / 'test.db'}")
    
    allowed_channels = [111111111, 222222222]
    with Session(engine) as session:
        settings = GuildSettings(
            guild_id=123456789,
            always_reply_channel_ids=json.dumps(allowed_channels),
        )
        session.add(settings)
        session.commit()
    
    # Allowed channels
    assert is_always_reply_channel(engine, 123456789, 111111111) is True
    assert is_always_reply_channel(engine, 123456789, 222222222) is True
    
    # Not in list
    assert is_always_reply_channel(engine, 123456789, 333333333) is False


def test_guild_settings_model_has_all_fields(tmp_path):
    """GuildSettings should have all the fields we need."""
    engine = init_db(f"sqlite:///{tmp_path / 'test.db'}")
    
    with Session(engine) as session:
        settings = GuildSettings(
            guild_id=123456789,
            setup_complete=True,
            public_role_id=111,
            always_reply_channel_ids='[222, 333]',
            log_channel_id=555,
            welcome_channel_id=666,
            welcome_message='Welcome {user}!',
            goodbye_message='Goodbye {user}!',
        )
        session.add(settings)
        session.commit()
    
    with Session(engine) as session:
        retrieved = session.get(GuildSettings, 123456789)
        assert retrieved.setup_complete is True
        assert retrieved.public_role_id == 111
        assert retrieved.log_channel_id == 555


def test_setup_wizard_loads_existing_settings(tmp_path):
    """SetupWizard should load existing settings."""
    engine = init_db(f"sqlite:///{tmp_path / 'test.db'}")
    
    with Session(engine) as session:
        settings = GuildSettings(guild_id=123456789, log_channel_id=888)
        session.add(settings)
        session.commit()
    
    guild = _mock_guild()
    user = _mock_user()
    
    wizard = SetupWizard(guild, engine, user, "TestBot")
    
    assert wizard.settings.get('log_channel_id') == 888


def test_setup_wizard_saves_settings(tmp_path):
    """SetupWizard should save settings correctly."""
    engine = init_db(f"sqlite:///{tmp_path / 'test.db'}")
    guild = _mock_guild()
    user = _mock_user()
    
    wizard = SetupWizard(guild, engine, user, "TestBot")
    wizard.settings['log_channel_id'] = 777
    wizard.settings['welcome_message'] = 'Hello!'
    wizard._save_settings()
    
    with Session(engine) as session:
        settings = session.get(GuildSettings, 123456789)
        assert settings.log_channel_id == 777
        assert settings.welcome_message == 'Hello!'
        assert settings.setup_complete is True


def test_public_role_picker_can_choose_role_beyond_first_24(tmp_path):
    engine = init_db(f"sqlite:///{tmp_path / 'test.db'}")
    guild = _mock_guild()
    guild.roles = [SimpleNamespace(id=guild.id)] + [
        SimpleNamespace(id=1000 + i, mention=f'<@&{1000 + i}>') for i in range(40)
    ]
    guild.get_role.side_effect = lambda role_id: next((r for r in guild.roles if r.id == role_id), None)
    wizard = SetupWizard(guild, engine, _mock_user())
    wizard.step_index = 1
    wizard._update_view()

    picker = next(item for item in wizard.children if isinstance(item, PublicRoleSelect))
    assert isinstance(picker, discord.ui.RoleSelect)
    picker._values = [guild.roles[-1]]
    interaction = SimpleNamespace(response=SimpleNamespace(edit_message=AsyncMock()))

    asyncio.run(picker.callback(interaction))

    assert wizard.settings['public_role_id'] == guild.roles[-1].id
    assert interaction.response.edit_message.await_args.kwargs['embed'].fields[0].value == guild.roles[-1].mention


def test_public_role_picker_can_restore_everyone(tmp_path):
    engine = init_db(f"sqlite:///{tmp_path / 'test.db'}")
    guild = _mock_guild()
    wizard = SetupWizard(guild, engine, _mock_user())
    wizard.step_index = 1
    wizard.settings['public_role_id'] = 42
    wizard._update_view()
    everyone = next(item for item in wizard.children if isinstance(item, EveryoneButton))
    interaction = SimpleNamespace(response=SimpleNamespace(edit_message=AsyncMock()))

    asyncio.run(everyone.callback(interaction))

    assert wizard.settings['public_role_id'] is None
    assert interaction.response.edit_message.await_args.kwargs['embed'].fields[0].value == '@everyone (default)'


def test_optional_steps_have_one_continue_that_preserves_settings(tmp_path):
    engine = init_db(f"sqlite:///{tmp_path / 'test.db'}")
    wizard = SetupWizard(_mock_guild(), engine, _mock_user())
    wizard.settings['public_role_id'] = 42
    wizard.settings['log_channel_id'] = 99
    interaction = SimpleNamespace(response=SimpleNamespace(edit_message=AsyncMock()))

    for step_index, label in ((1, 'Continue'), (2, 'Skip'), (3, 'Continue'), (4, 'Skip')):
        wizard.step_index = step_index
        wizard._update_view()
        assert [button.label for button in wizard.children if isinstance(button, NextButton)] == [label]
        assert 'Existing settings are kept' in wizard.build_embed().description
        next_button = next(button for button in wizard.children if isinstance(button, NextButton))
        asyncio.run(next_button.callback(interaction))
        assert wizard.step_index == step_index + 1

    assert wizard.settings['public_role_id'] == 42
    assert wizard.settings['log_channel_id'] == 99


def test_welcome_step_switches_from_skip_to_continue_when_configured(tmp_path):
    engine = init_db(f"sqlite:///{tmp_path / 'test.db'}")
    wizard = SetupWizard(_mock_guild(), engine, _mock_user())
    wizard.step_index = 4
    wizard._update_view()
    assert next(button for button in wizard.children if isinstance(button, NextButton)).label == 'Skip'

    wizard.settings['welcome_message'] = 'Welcome {user}!'
    wizard._update_view()
    assert next(button for button in wizard.children if isinstance(button, NextButton)).label == 'Continue'
