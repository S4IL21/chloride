from sqlmodel import SQLModel, Field, create_engine, select
from sqlalchemy import and_, inspect, or_, text
from pydantic_ai import ModelMessage
from pydantic import TypeAdapter
from typing import *
from datetime import datetime, timezone

from .utils import now

import logging
logger = logging.getLogger(__name__)

SCHEMA_VERSION = 8

adapter = TypeAdapter(ModelMessage)

class Message(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    channel_id: int = Field(index=True)
    guild_id: Optional[int] = Field(default=None, index=True)
    author_id: Optional[int] = Field(default=None, index=True)
    shared: Optional[bool] = Field(default=None, index=True)

    data: str

    created_at: datetime = Field(default_factory = now)

class Moderation(SQLModel, table=True):
    user_id: int = Field(primary_key=True)
    kind: str                                   # 'ban' | 'timeout'
    until: Optional[datetime] = None            # None -> permanent ban
    reason: Optional[str] = None
    created_at: datetime = Field(default_factory = now)

class Automation(SQLModel, table=True):
    name: str = Field(primary_key=True)
    event: str                            # discord.py event name e.g. `member_join`
    action: str                           # 'prompt' | 'code'
    payload: str
    channel_id: Optional[int] = None
    author_id: int
    guild_id: Optional[int] = None
    created_at: datetime = Field(default_factory = now)


class Warning(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    user_id: int = Field(index=True)
    guild_id: int = Field(index=True)
    moderator_id: int
    reason: str
    created_at: datetime = Field(default_factory=now)


class GuildSettings(SQLModel, table=True):
    """Per-server settings configured by server admins, not bot owners."""
    guild_id: int = Field(primary_key=True)
    setup_complete: bool = Field(default=False)
    
    # History sharing - which role determines "public" channels
    public_role_id: Optional[int] = None  # None = use @everyone
    
    # Always-reply channels (JSON list of channel IDs)
    always_reply_channel_ids: Optional[str] = None
    
    # Moderation log channel
    log_channel_id: Optional[int] = None
    
    # Welcome/goodbye
    welcome_channel_id: Optional[int] = None
    welcome_message: Optional[str] = None
    goodbye_message: Optional[str] = None


_GUILDSETTINGS_COLUMNS = (
    'guild_id',
    'setup_complete',
    'public_role_id',
    'always_reply_channel_ids',
    'log_channel_id',
    'welcome_channel_id',
    'welcome_message',
    'goodbye_message',
)


def _rebuild_guildsettings(connection):
    """Replace guildsettings with the current column set, preserving shared data."""
    existing = {column['name'] for column in inspect(connection).get_columns('guildsettings')}
    selected = [
        column if column in existing else f"NULL AS {column}"
        for column in _GUILDSETTINGS_COLUMNS
    ]
    connection.execute(text("DROP TABLE IF EXISTS guildsettings_new"))
    connection.execute(text("""
        CREATE TABLE guildsettings_new (
            guild_id BIGINT PRIMARY KEY,
            setup_complete BOOLEAN DEFAULT 0,
            public_role_id BIGINT,
            always_reply_channel_ids TEXT,
            log_channel_id BIGINT,
            welcome_channel_id BIGINT,
            welcome_message TEXT,
            goodbye_message TEXT
        )
    """))
    connection.execute(text(
        "INSERT INTO guildsettings_new ("
        + ", ".join(_GUILDSETTINGS_COLUMNS)
        + ") SELECT "
        + ", ".join(selected)
        + " FROM guildsettings"
    ))
    connection.execute(text("DROP TABLE guildsettings"))
    connection.execute(text("ALTER TABLE guildsettings_new RENAME TO guildsettings"))


def repair_sqlite_database(db_path: str) -> bool:
    """Remove deprecated NOT NULL columns from a live SQLite database.

    This uses only the standard library so it can repair a database even when
    the installed Chloride package is older than this source checkout.
    """
    import sqlite3
    from pathlib import Path

    path = Path(db_path)
    if not path.is_file():
        raise FileNotFoundError(path)

    connection = sqlite3.connect(path)
    try:
        tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        if 'guildsettings' not in tables:
            return False

        columns = [
            row[1]
            for row in connection.execute("PRAGMA table_info(guildsettings)")
        ]
        deprecated = {
            'language', 'prefix', 'rate_limit', 'bot_channel_ids', 'disabled_commands',
            'auto_mod_enabled', 'history_retention_days', 'embed_responses', 'show_typing',
            'delete_command_messages', 'always_reply_channel_id', 'interactive_buttons',
        }
        if not deprecated.intersection(columns):
            return False

        existing = set(columns)
        selected = [
            column if column in existing else f"NULL AS {column}"
            for column in _GUILDSETTINGS_COLUMNS
        ]
        if 'always_reply_channel_ids' not in existing and 'always_reply_channel_id' in existing:
            selected[_GUILDSETTINGS_COLUMNS.index('always_reply_channel_ids')] = (
                "CASE WHEN always_reply_channel_id IS NULL THEN NULL "
                "ELSE '[' || always_reply_channel_id || ']' END"
            )

        connection.execute("BEGIN")
        connection.execute("DROP TABLE IF EXISTS guildsettings_new")
        connection.execute("""
            CREATE TABLE guildsettings_new (
                guild_id BIGINT PRIMARY KEY,
                setup_complete BOOLEAN DEFAULT 0,
                public_role_id BIGINT,
                always_reply_channel_ids TEXT,
                log_channel_id BIGINT,
                welcome_channel_id BIGINT,
                welcome_message TEXT,
                goodbye_message TEXT
            )
        """)
        connection.execute(
            "INSERT INTO guildsettings_new ("
            + ", ".join(_GUILDSETTINGS_COLUMNS)
            + ") SELECT "
            + ", ".join(selected)
            + " FROM guildsettings"
        )
        connection.execute("DROP TABLE guildsettings")
        connection.execute("ALTER TABLE guildsettings_new RENAME TO guildsettings")
        connection.commit()
        return True
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def init_db(db_uri: str):
    logger.debug("Creating database engine @ %s", db_uri)
    engine = create_engine(db_uri)
    SQLModel.metadata.create_all(engine)
    _migrate_schema(engine)
    return engine


def _migrate_schema(engine):
    """Apply small, additive migrations without requiring an external CLI."""
    with engine.begin() as connection:
        connection.execute(text(
            "CREATE TABLE IF NOT EXISTS chloride_schema "
            "(id INTEGER PRIMARY KEY, version INTEGER NOT NULL)"
        ))
        version = connection.execute(text(
            "SELECT version FROM chloride_schema WHERE id = 1"
        )).scalar_one_or_none()
        if version is not None and version > SCHEMA_VERSION:
            raise RuntimeError(
                f"Database schema version {version} is newer than this Chloride build supports ({SCHEMA_VERSION})."
            )

        columns = {column['name'] for column in inspect(connection).get_columns('automation')}
        if 'guild_id' not in columns:
            connection.execute(text("ALTER TABLE automation ADD COLUMN guild_id BIGINT"))
            logger.info("Migrated automation records to guild-scoped schema")

        message_columns = {column['name'] for column in inspect(connection).get_columns('message')}
        added_message_columns = False
        for column, definition in (
            ('guild_id', 'BIGINT'),
            ('author_id', 'BIGINT'),
            ('shared', 'BOOLEAN'),
        ):
            if column not in message_columns:
                connection.execute(text(f"ALTER TABLE message ADD COLUMN {column} {definition}"))
                added_message_columns = True
        if added_message_columns:
            logger.info("Migrated conversation history to scoped storage")

        # Keep only columns that still exist on GuildSettings. Older builds added
        # required columns (language, prefix, etc.) that the model no longer writes.
        gs_columns = {column['name'] for column in inspect(connection).get_columns('guildsettings')}
        gs_kept_columns = [
            ('setup_complete', 'BOOLEAN DEFAULT 0'),
            ('public_role_id', 'BIGINT'),
            ('always_reply_channel_ids', 'TEXT'),
            ('log_channel_id', 'BIGINT'),
            ('welcome_channel_id', 'BIGINT'),
            ('welcome_message', 'TEXT'),
            ('goodbye_message', 'TEXT'),
        ]
        added_gs_columns = False
        for column, definition in gs_kept_columns:
            if column not in gs_columns:
                connection.execute(text(f"ALTER TABLE guildsettings ADD COLUMN {column} {definition}"))
                added_gs_columns = True
        if added_gs_columns:
            logger.info("Added missing guild settings columns")

        # Create Warning table if it doesn't exist (v5)
        tables = inspect(connection).get_table_names()
        if 'warning' not in tables:
            connection.execute(text(
                "CREATE TABLE warning ("
                "id INTEGER PRIMARY KEY, "
                "user_id BIGINT NOT NULL, "
                "guild_id BIGINT NOT NULL, "
                "moderator_id BIGINT NOT NULL, "
                "reason TEXT NOT NULL, "
                "created_at TIMESTAMP NOT NULL)"
            ))
            connection.execute(text("CREATE INDEX ix_warning_user_id ON warning (user_id)"))
            connection.execute(text("CREATE INDEX ix_warning_guild_id ON warning (guild_id)"))
            logger.info("Created warning table for moderation system")

        # Migrate old single always-reply channel into the JSON list.
        gs_columns = {column['name'] for column in inspect(connection).get_columns('guildsettings')}
        if 'always_reply_channel_id' in gs_columns and 'always_reply_channel_ids' in gs_columns:
            connection.execute(text(
                "UPDATE guildsettings SET always_reply_channel_ids = "
                "'[' || always_reply_channel_id || ']' "
                "WHERE always_reply_channel_id IS NOT NULL "
                "AND (always_reply_channel_ids IS NULL OR always_reply_channel_ids = '')"
            ))
            logger.info("Migrated single always-reply channel to multi-channel list")

        # Rebuild guildsettings without deprecated NOT NULL columns (language, prefix, etc.).
        # Re-fetch columns because earlier steps may have just added the ones we keep.
        gs_columns = {column['name'] for column in inspect(connection).get_columns('guildsettings')}
        deprecated_columns = {
            'language', 'prefix', 'rate_limit', 'bot_channel_ids', 'disabled_commands',
            'auto_mod_enabled', 'history_retention_days', 'embed_responses', 'show_typing',
            'delete_command_messages', 'always_reply_channel_id', 'interactive_buttons',
        }
        if deprecated_columns & gs_columns:
            _rebuild_guildsettings(connection)
            logger.info("Rebuilt guild settings without deprecated columns")

        final_columns = {column['name'] for column in inspect(connection).get_columns('guildsettings')}
        leftover = deprecated_columns & final_columns
        if leftover:
            raise RuntimeError(
                "Guild settings migration failed; deprecated columns remain: "
                + ", ".join(sorted(leftover))
            )

        if version is None:
            connection.execute(text(
                "INSERT INTO chloride_schema (id, version) VALUES (1, :version)"
            ), {'version': SCHEMA_VERSION})
        elif version < SCHEMA_VERSION:
            connection.execute(text(
                "UPDATE chloride_schema SET version = :version WHERE id = 1"
            ), {'version': SCHEMA_VERSION})


def visible_history_statement(channel_id: int, guild_id: Optional[int], author_id: Optional[int], limit: int = 100):
    """Select history visible in this channel without crossing private-channel boundaries."""
    scopes = [Message.channel_id == channel_id]
    if author_id is not None:
        scopes.append(Message.author_id == author_id)
    if guild_id is not None:
        scopes.append(and_(Message.guild_id == guild_id, Message.shared.is_(True)))
    return select(Message).where(or_(*scopes)).order_by(Message.created_at.desc()).limit(limit)
