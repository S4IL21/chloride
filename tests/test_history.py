import sqlite3
from datetime import datetime, timezone

from sqlalchemy import create_engine, inspect, text
from sqlmodel import Session

from chloride.history import Message, SCHEMA_VERSION, init_db, repair_sqlite_database, visible_history_statement


def test_init_db_is_idempotent(tmp_path):
    uri = f"sqlite:///{tmp_path / 'history.db'}"

    init_db(uri).dispose()
    engine = init_db(uri)

    with engine.connect() as connection:
        version = connection.execute(text(
            "SELECT version FROM chloride_schema WHERE id = 1"
        )).scalar_one()
    assert version == SCHEMA_VERSION
    assert 'guildsettings' in inspect(engine).get_table_names()


def test_init_db_migrates_legacy_automation_table(tmp_path):
    uri = f"sqlite:///{tmp_path / 'legacy.db'}"
    legacy = create_engine(uri)
    with legacy.begin() as connection:
        connection.execute(text(
            "CREATE TABLE automation ("
            "name VARCHAR PRIMARY KEY, event VARCHAR NOT NULL, action VARCHAR NOT NULL, "
            "payload VARCHAR NOT NULL, channel_id BIGINT, author_id BIGINT NOT NULL, created_at DATETIME NOT NULL)"
        ))
        connection.execute(text(
            "INSERT INTO automation "
            "(name, event, action, payload, channel_id, author_id, created_at) "
            "VALUES ('legacy', 'member_join', 'prompt', 'hello', 5, 42, '2026-01-01')"
        ))
    legacy.dispose()

    engine = init_db(uri)
    columns = {column['name'] for column in inspect(engine).get_columns('automation')}
    with engine.connect() as connection:
        row = connection.execute(text(
            "SELECT name, guild_id FROM automation WHERE name = 'legacy'"
        )).one()

    assert 'guild_id' in columns
    assert row.name == 'legacy'
    assert row.guild_id is None


def test_init_db_migrates_legacy_message_table_without_losing_rows(tmp_path):
    uri = f"sqlite:///{tmp_path / 'legacy-message.db'}"
    legacy = create_engine(uri)
    with legacy.begin() as connection:
        connection.execute(text(
            "CREATE TABLE message ("
            "id INTEGER PRIMARY KEY, channel_id BIGINT NOT NULL, data VARCHAR NOT NULL, created_at DATETIME NOT NULL)"
        ))
        connection.execute(text(
            "INSERT INTO message (id, channel_id, data, created_at) "
            "VALUES (1, 5, '{}', '2026-01-01')"
        ))
    legacy.dispose()

    engine = init_db(uri)
    columns = {column['name'] for column in inspect(engine).get_columns('message')}
    with engine.connect() as connection:
        row = connection.execute(text(
            "SELECT id, channel_id, guild_id, author_id, shared FROM message WHERE id = 1"
        )).one()

    assert {'guild_id', 'author_id', 'shared'}.issubset(columns)
    assert tuple(row) == (1, 5, None, None, None)


def test_visible_history_combines_channel_server_and_personal_scopes(tmp_path):
    engine = init_db(f"sqlite:///{tmp_path / 'scopes.db'}")
    timestamp = datetime(2026, 1, 1, tzinfo=timezone.utc)
    rows = [
        Message(id=1, channel_id=5, data='legacy-current', created_at=timestamp),
        Message(id=2, channel_id=6, data='legacy-other', created_at=timestamp),
        Message(id=3, channel_id=6, guild_id=10, author_id=99, shared=True, data='server-public', created_at=timestamp),
        Message(id=4, channel_id=7, guild_id=10, author_id=99, shared=False, data='server-private', created_at=timestamp),
        Message(id=5, channel_id=8, guild_id=20, author_id=42, shared=False, data='personal-other-server', created_at=timestamp),
    ]
    with Session(engine) as session:
        session.add_all(rows)
        session.commit()
        visible = session.exec(visible_history_statement(5, 10, 42)).all()

    assert {message.data for message in visible} == {
        'legacy-current', 'server-public', 'personal-other-server',
    }


def test_init_db_migrates_legacy_guildsettings(tmp_path):
    """GuildSettings should be migrated to include new columns and migrate always_reply to multi-channel."""
    uri = f"sqlite:///{tmp_path / 'legacy-gs.db'}"
    legacy = create_engine(uri)
    with legacy.begin() as connection:
        # Create old-style guildsettings with only always_reply_channel_id
        connection.execute(text(
            "CREATE TABLE guildsettings ("
            "guild_id BIGINT PRIMARY KEY, always_reply_channel_id BIGINT)"
        ))
        connection.execute(text(
            "INSERT INTO guildsettings (guild_id, always_reply_channel_id) VALUES (123, 456)"
        ))
    legacy.dispose()

    engine = init_db(uri)
    columns = {column['name'] for column in inspect(engine).get_columns('guildsettings')}
    
    # Check that new columns exist
    assert 'setup_complete' in columns
    assert 'public_role_id' in columns
    assert 'always_reply_channel_ids' in columns  # New multi-channel column
    assert 'log_channel_id' in columns
    
    # Check that existing data is migrated to multi-channel format
    with engine.connect() as connection:
        row = connection.execute(text(
            "SELECT guild_id, always_reply_channel_ids FROM guildsettings WHERE guild_id = 123"
        )).one()
    assert row.guild_id == 123
    assert row.always_reply_channel_ids == '[456]'  # Migrated to JSON array
    assert 'always_reply_channel_id' not in columns


def test_init_db_drops_legacy_not_null_columns(tmp_path):
    """Old required columns must not survive, or new inserts fail."""
    uri = f"sqlite:///{tmp_path / 'legacy-not-null.db'}"
    legacy = create_engine(uri)
    with legacy.begin() as connection:
        connection.execute(text(
            "CREATE TABLE guildsettings ("
            "guild_id BIGINT PRIMARY KEY, "
            "language VARCHAR(10) NOT NULL, "
            "show_typing BOOLEAN NOT NULL, "
            "setup_complete BOOLEAN DEFAULT 0)"
        ))
        connection.execute(text(
            "INSERT INTO guildsettings (guild_id, language, show_typing, setup_complete) "
            "VALUES (123, 'en', 1, 1)"
        ))
    legacy.dispose()

    engine = init_db(uri)
    columns = {column['name'] for column in inspect(engine).get_columns('guildsettings')}
    assert 'language' not in columns
    assert 'show_typing' not in columns

    with engine.begin() as connection:
        connection.execute(text(
            "INSERT INTO guildsettings (guild_id, setup_complete) VALUES (456, 0)"
        ))
        setup_complete = connection.execute(text(
            "SELECT setup_complete FROM guildsettings WHERE guild_id = 123"
        )).scalar_one()
    assert bool(setup_complete) is True


def test_repair_sqlite_database_removes_legacy_language_column(tmp_path):
    db_path = tmp_path / 'live.db'
    connection = sqlite3.connect(db_path)
    connection.execute(
        "CREATE TABLE guildsettings ("
        "guild_id INTEGER PRIMARY KEY, setup_complete BOOLEAN, "
        "language VARCHAR NOT NULL, always_reply_channel_id INTEGER)"
    )
    connection.execute(
        "INSERT INTO guildsettings VALUES (123, 1, 'en', 456)"
    )
    connection.commit()
    connection.close()

    assert repair_sqlite_database(str(db_path)) is True

    connection = sqlite3.connect(db_path)
    columns = [row[1] for row in connection.execute("PRAGMA table_info(guildsettings)")]
    row = connection.execute(
        "SELECT setup_complete, always_reply_channel_ids FROM guildsettings WHERE guild_id = 123"
    ).fetchone()
    connection.execute(
        "INSERT INTO guildsettings (guild_id, setup_complete) VALUES (1040938850765246487, 0)"
    )
    connection.commit()
    connection.close()

    assert 'language' not in columns
    assert row == (1, '[456]')
