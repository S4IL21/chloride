"""Tests for the per-server setup and settings system."""

import json
from types import SimpleNamespace
from unittest.mock import MagicMock

from sqlmodel import Session

from chloride.history import GuildSettings, init_db
from chloride.setup import (
    DEFAULTS,
    SetupWizard,
    SettingsView,
    get_guild_settings,
    is_channel_allowed,
)


def _mock_guild(guild_id: int = 123456789):
    guild = MagicMock()
    guild.id = guild_id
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
        'always_reply_channel_id',
        'bot_channel_ids',
        'prefix',
        'language',
        'rate_limit',
        'disabled_commands',
        'log_channel_id',
        'welcome_channel_id',
        'welcome_message',
        'goodbye_message',
        'auto_mod_enabled',
        'history_retention_days',
        'embed_responses',
        'show_typing',
        'delete_command_messages',
    }
    assert set(DEFAULTS.keys()) == expected_keys


def test_get_guild_settings_creates_defaults(tmp_path):
    """get_guild_settings should return defaults for a new guild."""
    engine = init_db(f"sqlite:///{tmp_path / 'test.db'}")
    
    settings = get_guild_settings(engine, 123456789)
    
    assert settings.guild_id == 123456789
    assert settings.language == 'en'
    assert settings.public_role_id is None
    assert settings.show_typing is True


def test_get_guild_settings_returns_existing(tmp_path):
    """get_guild_settings should return existing settings."""
    engine = init_db(f"sqlite:///{tmp_path / 'test.db'}")
    
    # Create settings
    with Session(engine) as session:
        settings = GuildSettings(guild_id=123456789, language='es', prefix='!')
        session.add(settings)
        session.commit()
    
    # Retrieve
    settings = get_guild_settings(engine, 123456789)
    
    assert settings.language == 'es'
    assert settings.prefix == '!'


def test_is_channel_allowed_no_restriction(tmp_path):
    """is_channel_allowed should return True when no restriction is set."""
    engine = init_db(f"sqlite:///{tmp_path / 'test.db'}")
    
    assert is_channel_allowed(engine, 123456789, 111111111) is True


def test_is_channel_allowed_with_restriction(tmp_path):
    """is_channel_allowed should respect bot_channel_ids restriction."""
    engine = init_db(f"sqlite:///{tmp_path / 'test.db'}")
    
    allowed_channels = [111111111, 222222222]
    with Session(engine) as session:
        settings = GuildSettings(
            guild_id=123456789,
            bot_channel_ids=json.dumps(allowed_channels),
        )
        session.add(settings)
        session.commit()
    
    # Allowed channel
    assert is_channel_allowed(engine, 123456789, 111111111) is True
    assert is_channel_allowed(engine, 123456789, 222222222) is True
    
    # Not allowed channel
    assert is_channel_allowed(engine, 123456789, 333333333) is False


def test_guild_settings_model_has_all_fields(tmp_path):
    """GuildSettings should have all the fields we need."""
    engine = init_db(f"sqlite:///{tmp_path / 'test.db'}")
    
    with Session(engine) as session:
        settings = GuildSettings(
            guild_id=123456789,
            setup_complete=True,
            public_role_id=111,
            always_reply_channel_id=222,
            bot_channel_ids='[333, 444]',
            log_channel_id=555,
            prefix='!',
            disabled_commands='["foo", "bar"]',
            language='es',
            rate_limit='5/m',
            welcome_channel_id=666,
            welcome_message='Welcome {user}!',
            goodbye_message='Goodbye {user}!',
            auto_mod_enabled=True,
            history_retention_days=30,
            embed_responses=False,
            show_typing=False,
            delete_command_messages=True,
        )
        session.add(settings)
        session.commit()
    
    with Session(engine) as session:
        retrieved = session.get(GuildSettings, 123456789)
        assert retrieved.setup_complete is True
        assert retrieved.public_role_id == 111
        assert retrieved.language == 'es'
        assert retrieved.rate_limit == '5/m'
        assert retrieved.show_typing is False


def test_setup_wizard_loads_existing_settings(tmp_path):
    """SetupWizard should load existing settings."""
    engine = init_db(f"sqlite:///{tmp_path / 'test.db'}")
    
    with Session(engine) as session:
        settings = GuildSettings(guild_id=123456789, language='fr', prefix='?')
        session.add(settings)
        session.commit()
    
    guild = _mock_guild()
    user = _mock_user()
    
    wizard = SetupWizard(guild, engine, user)
    
    assert wizard.settings.get('language') == 'fr'
    assert wizard.settings.get('prefix') == '?'


def test_setup_wizard_saves_settings(tmp_path):
    """SetupWizard should save settings correctly."""
    engine = init_db(f"sqlite:///{tmp_path / 'test.db'}")
    guild = _mock_guild()
    user = _mock_user()
    
    wizard = SetupWizard(guild, engine, user)
    wizard.settings['language'] = 'de'
    wizard.settings['prefix'] = '!!'
    wizard._save_settings()
    
    with Session(engine) as session:
        settings = session.get(GuildSettings, 123456789)
        assert settings.language == 'de'
        assert settings.prefix == '!!'
