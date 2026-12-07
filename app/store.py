import time
import uuid

from sqlalchemy import (JSON, Boolean, Column, Float, Integer, MetaData, String,
                        Table, Text, create_engine, insert,
                        select, update)
from sqlalchemy.exc import IntegrityError

metadata = MetaData()
messages = Table("messages", metadata,
    Column("id", String, primary_key=True),
    Column("provider_id", String, unique=True, nullable=False),
    Column("message_id", String, nullable=False, index=True),
    Column("payload", JSON, nullable=False),
    Column("status", String, nullable=False),
    Column("plan", JSON), Column("resolution", String),
    Column("attempts", Integer, nullable=False, default=0),
    Column("due", Float, nullable=False), Column("lease_until", Float),
    Column("owner", String), Column("error", String))
actions = Table("actions", metadata,
    Column("key", String, primary_key=True), Column("message", String, nullable=False),
    Column("ticket_id", String, nullable=False), Column("result", JSON))
settings = Table("settings", metadata, Column("key", String, primary_key=True), Column("value", JSON))
tickets = Table("demo_tickets", metadata,
    Column("id", String, primary_key=True), Column("summary", Text),
    Column("manual", Boolean, default=False), Column("items", JSON, nullable=False))
demo_keys = Table("demo_keys", metadata, Column("key", String, primary_key=True), Column("result", JSON))

mailbox_leases = Table("mailbox_leases", metadata, Column("key", String, primary_key=True),
    Column("owner", String), Column("until", Float, nullable=False))


class Store:
    def __init__(self, url):
        self.engine = create_engine(url, connect_args={"check_same_thread": False} if url.startswith("sqlite") else {})
        # Serialize initial schema creation across API/worker on PostgreSQL.
        if self.engine.dialect.name == "postgresql":
            with self.engine.begin() as c:
                c.exec_driver_sql("SELECT pg_advisory_xact_lock(78214639)")
                metadata.create_all(c)
        else:
            metadata.create_all(self.engine)
        try:
            with self.engine.begin() as c:
                c.execute(insert(settings).values(key="paused", value=False))
        except IntegrityError:
            pass

    def ingest(self, mail, status="pending", error=None):
        identity = str(uuid.uuid4())
        try:
            with self.engine.begin() as c:
                c.execute(insert(messages).values(id=identity, provider_id=mail.provider_id,
                    message_id=mail.message_id, payload=mail.model_dump(), status=status, error=error, due=time.time(), attempts=0))
            return identity
        except IntegrityError:
            with self.engine.connect() as c:
                return c.execute(select(messages.c.id).where(messages.c.provider_id == mail.provider_id)).scalar_one()

    def paused(self):
        with self.engine.connect() as c:
            return c.execute(select(settings.c.value).where(settings.c.key == "paused")).scalar_one()

    def pause(self, value):
        with self.engine.begin() as c:
            c.execute(update(settings).where(settings.c.key == "paused").values(value=value))

    def list_messages(self):
        with self.engine.connect() as c:
            rows = [dict(r) for r in c.execute(select(messages).order_by(messages.c.due)).mappings()]
            for row in rows:
                row["actions"] = [dict(a) for a in c.execute(select(actions).where(actions.c.message == row["id"])).mappings()]
            return rows

    def claim(self):
        now = time.time()
        owner = str(uuid.uuid4())
        # Compare-and-set also works in SQLite. PostgreSQL workers may select the
        # same candidate, but only one can acquire its lease.
        with self.engine.begin() as c:
            row = c.execute(select(messages).where(
                messages.c.status.in_(["pending", "retry", "working"]), messages.c.due <= now,
                (messages.c.lease_until.is_(None) | (messages.c.lease_until < now))
            ).order_by(messages.c.due).limit(1)).mappings().first()
            if not row:
                return None
            result = c.execute(update(messages).where(messages.c.id == row["id"],
                messages.c.status.in_(["pending", "retry", "working"]), messages.c.due <= now,
                (messages.c.lease_until.is_(None) | (messages.c.lease_until < now))
            ).values(status="working", owner=owner, lease_until=now + 300, attempts=messages.c.attempts + 1))
            if result.rowcount != 1:
                return None
            return dict(c.execute(select(messages).where(messages.c.id == row["id"])).mappings().one())

    def save(self, job, **values):
        with self.engine.begin() as c:
            result = c.execute(update(messages).where(messages.c.id == job["id"],
                messages.c.owner == job["owner"], messages.c.lease_until > time.time()).values(**values))
            if result.rowcount != 1:
                raise RuntimeError("lease_lost")

    def linked(self, references):
        with self.engine.connect() as c:
            return list(c.execute(select(actions.c.ticket_id).join(messages, actions.c.message == messages.c.id)
                .where(messages.c.message_id.in_(references)).distinct()).scalars())

    def action(self, key):
        with self.engine.connect() as c:
            row = c.execute(select(actions).where(actions.c.key == key)).mappings().first()
            return dict(row) if row else None

    def record(self, key, message, ticket_id, result):
        try:
            with self.engine.begin() as c:
                c.execute(insert(actions).values(key=key, message=message, ticket_id=ticket_id, result=result))
        except IntegrityError:
            pass

