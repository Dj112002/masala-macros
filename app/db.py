"""Database setup: one engine for the whole app, short-lived sessions for each operation.

Usage:
    from app.db import init_db
    Session = init_db("sqlite:///instance/nutrition_guide.db")   # creates the file + tables if needed
    with Session() as session:                                     # one session per small task
        session.add(FeedbackEvent(analysis_id="a1b2", event_type="rename", item="Rice"))
        session.commit()

Why short-lived sessions? A SQLAlchemy session is NOT safe to share between threads, and the
nutrition lookup runs several foods in parallel threads. Each thread therefore opens its own
session, does one small job, and closes it again.

In development the database is a single SQLite file; in production (milestone 9) the same code
runs on Postgres by changing DATABASE_URL.
"""

from __future__ import annotations

from pathlib import Path

from sqlalchemy import create_engine, event
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session, sessionmaker

from app.models import Base


def init_db(database_url: str, tables: list | None = None) -> sessionmaker[Session]:
    """Create the engine and any missing tables; return a factory that makes new sessions.

    `tables`: only create these (e.g. [FeedbackEvent.__table__] for the feedback database).
    None = every table.

    Note: `create_all` only creates tables that don't exist yet; it never changes existing ones.
    Once the schema starts changing, Alembic migrations will replace this (planned for later).
    """
    url = make_url(database_url)
    is_sqlite = url.get_backend_name() == "sqlite"
    engine_kwargs: dict = {}

    if is_sqlite:
        # Let connections be used from the lookup worker threads, and wait up to 10 s if another
        # thread is writing at the same moment (instead of failing with "database is locked").
        engine_kwargs["connect_args"] = {"check_same_thread": False, "timeout": 10}
        if url.database in (None, "", ":memory:"):
            # An in-memory database lives inside ONE connection, and sharing one connection between
            # the parallel lookup threads fails randomly ("bad parameter or other API misuse").
            raise ValueError("In-memory SQLite is not supported; use a file, e.g. sqlite:///<tmp_path>/test.db in tests.")
        # "sqlite:///instance/app.db" fails if the "instance" folder doesn't exist yet.
        Path(url.database).expanduser().parent.mkdir(parents=True, exist_ok=True)

    engine = create_engine(url, **engine_kwargs)

    if is_sqlite:
        @event.listens_for(engine, "connect")
        def _sqlite_pragmas(dbapi_connection, _connection_record):
            # WAL ("write-ahead log") mode lets readers keep reading while one thread writes.
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.close()

    Base.metadata.create_all(engine, tables=tables)
    # expire_on_commit=False: objects stay readable after commit, even once the session is closed.
    return sessionmaker(engine, expire_on_commit=False)
