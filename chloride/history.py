from sqlmodel import SQLModel, Field, create_engine, select
from sqlalchemy import and_, inspect, or_, text
from pydantic_ai import ModelMessage
from pydantic import TypeAdapter
from typing import *
from datetime import datetime, timezone

from .utils import now

import logging
logger = logging.getLogger(__name__)

SCHEMA_VERSION = 3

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


class GuildSettings(SQLModel, table=True):
    guild_id: int = Field(primary_key=True)
    always_reply_channel_id: Optional[int] = None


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

        if version is None:
            connection.execute(text(
                "INSERT INTO chloride_schema (id, version) VALUES (1, :version)"
            ), {'version': SCHEMA_VERSION})
        elif version < SCHEMA_VERSION:
            connection.execute(text(
                "UPDATE chloride_schema SET version = :version WHERE id = 1"
            ), {'version': SCHEMA_VERSION})


def visible_history_statement(channel_id: int, guild_id: Optional[int], author_id: Optional[int]):
    """Select history visible in this channel without crossing private-channel boundaries."""
    scopes = [Message.channel_id == channel_id]
    if author_id is not None:
        scopes.append(Message.author_id == author_id)
    if guild_id is not None:
        scopes.append(and_(Message.guild_id == guild_id, Message.shared.is_(True)))
    return select(Message).where(or_(*scopes)).order_by(Message.created_at.desc())
