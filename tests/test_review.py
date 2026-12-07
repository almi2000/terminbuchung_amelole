"""Independent regression checks by the code-review agent."""
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import select, update

from app.adapters import Bedrock, DemoModel, DemoTickets, NeedsReview, TicketHTTP
from app.api import create_app
from app.models import Incoming, Proposal
from app.service import Processor
from app.store import Store, messages, settings

TOKEN = "independent-review-token-123456789"


@pytest.fixture
def system(tmp_path):
    store = Store(f"sqlite:///{tmp_path}/review.db")
    ticket = DemoTickets(store)
    return store, ticket


def incoming(identity="1", **fields):
    return Incoming(provider_id=identity, message_id=f"<{identity}>", sender="mieter@example.test",
                    subject="Heizung", body="Die Heizung ist kalt.", **fields)


def test_parallel_ingress_has_one_job(system):
    store, _ = system
    with ThreadPoolExecutor(max_workers=8) as executor:
        ids = list(executor.map(lambda _: store.ingest(incoming()), range(32)))
    assert len(set(ids)) == 1
    assert len(store.list_messages()) == 1


def test_parallel_claim_has_one_owner(system):
    store, _ = system
    store.ingest(incoming())
    with ThreadPoolExecutor(max_workers=8) as executor:
        claims = list(executor.map(lambda _: store.claim(), range(16)))
    assert len([claim for claim in claims if claim]) == 1


def test_expired_worker_cannot_overwrite_new_owner(system):
    store, _ = system
    store.ingest(incoming())
    old = store.claim()
    with store.engine.begin() as connection:
        connection.execute(update(messages).values(lease_until=0))
    new = store.claim()
    assert new["owner"] != old["owner"]
    with pytest.raises(RuntimeError, match="lease_lost"):
        store.save(old, status="done")
    store.save(new, status="done")


def test_auth_covers_mutations_and_sensitive_reads(system):
    store, ticket = system
    client = TestClient(create_app(store, ticket, DemoModel(), TOKEN, demo=True))
    for method, path, body in [
        ("GET", "/health", None), ("GET", "/messages", None),
        ("GET", "/demo/tickets", None), ("POST", "/messages", incoming().model_dump()),
        ("PUT", "/pause", {"paused": True}), ("POST", "/demo/process", None),
        ("POST", "/messages/x/retry", None),
        ("PUT", "/demo/tickets/x/takeover", None),
    ]:
        assert client.request(method, path, json=body).status_code == 401


def test_unknown_model_ticket_never_reaches_ticket_api(system):
    store, ticket = system
    class UnknownTicket:
        def propose(self, *_):
            return Proposal.model_validate({"concerns": [{"summary": "x", "disposition": "existing", "ticket_id": "foreign"}]})
    store.ingest(incoming())
    Processor(store, ticket, UnknownTicket()).run_once()
    assert store.list_messages()[0]["status"] == "review"
    assert ticket.candidates("", "") == []


def test_bedrock_rejects_extra_action_and_invalid_json():
    adapter = Bedrock.__new__(Bedrock)
    adapter.model_id = "stub"
    for text in ['{"concerns":[],"send_email":true}', 'not-json']:
        adapter.client = SimpleNamespace(converse=lambda **kwargs: {
            "output": {"message": {"content": [{"text": text}]}}})
        with pytest.raises(ValidationError):
            adapter.propose(incoming(), [], [])


def test_http_ticket_retains_prefix_and_idempotency(monkeypatch):
    for name in ("ALL_PROXY", "HTTPS_PROXY", "HTTP_PROXY", "all_proxy", "https_proxy", "http_proxy"):
        monkeypatch.delenv(name, raising=False)
    seen = []
    adapter = TicketHTTP("https://example.test/internal/v1", "secret")
    adapter.client.close()
    def handler(request):
        seen.append(request)
        return httpx.Response(200, json={"ticket_id": "1"})
    adapter.client = httpx.Client(base_url="https://example.test/internal/v1/",
        headers={"Authorization": "Bearer secret"}, transport=httpx.MockTransport(handler))
    adapter.apply("stable-key", {"message": {}, "concern": {}})
    assert seen[0].url.path == "/internal/v1/assistant-actions"
    assert seen[0].headers["Idempotency-Key"] == "stable-key"
    assert seen[0].headers["Authorization"] == "Bearer secret"


def test_worker_restart_reuses_persisted_plan(system):
    store, ticket = system
    class LostResponse:
        candidates = ticket.candidates
        get = ticket.get
        def apply(self, key, payload):
            ticket.apply(key, payload)
            raise TimeoutError()
    store.ingest(incoming())
    Processor(store, LostResponse(), DemoModel()).run_once()
    with store.engine.begin() as connection:
        connection.execute(update(messages).values(due=0))
    class MustNotReplan:
        def propose(self, *_):
            pytest.fail("Persisted plan must survive a new processor")
    Processor(store, ticket, MustNotReplan()).run_once()
    assert store.list_messages()[0]["status"] == "done"
    assert len(ticket.candidates("", "")) == 1
    assert len(ticket.candidates("", "")[0]["items"]) == 1


def test_stale_claim_does_not_reopen_completed_job(system):
    from sqlalchemy import event
    store, ticket = system
    store.ingest(incoming())
    triggered = False
    @event.listens_for(store.engine, "before_cursor_execute")
    def finish_before_compare_and_set(connection, cursor, statement, parameters, context, many):
        nonlocal triggered
        if not triggered and statement.startswith("UPDATE messages SET") and "attempts=(messages.attempts +" in statement:
            triggered = True
            Processor(store, ticket, DemoModel()).run_once()
    try:
        claim = store.claim()
    finally:
        event.remove(store.engine, "before_cursor_execute", finish_before_compare_and_set)
    assert triggered
    assert claim is None
    assert store.list_messages()[0]["status"] == "done"


class FakeIMAP:
    def __init__(self, raw_messages, validity="42"):
        self.raw_messages = raw_messages
        self.validity = validity
    def __enter__(self):
        return self
    def __exit__(self, *args):
        return False
    def login(self, *args):
        return "OK", []
    def select(self, *args, **kwargs):
        return "OK", []
    def response(self, name):
        return name, [self.validity.encode()]
    def uid(self, command, *args):
        if command == "search":
            return "OK", [b" ".join(str(uid).encode() for uid in self.raw_messages)]
        return "OK", [(b"body", self.raw_messages[int(args[0])])]


def test_imap_poison_is_visible_and_later_mail_ingested(system, monkeypatch):
    from app.mailbox import IMAPMailbox
    store, _ = system
    box = IMAPMailbox(store)
    box.set_state("imap_cursor", {"validity": "42", "uid": 0})
    fake = FakeIMAP({1: b"Subject: invalid sender\r\n\r\nMissing From", 2:
        b"From: mieter@example.test\r\nSubject: Heizung\r\nMessage-ID: <2>\r\n\r\nKalt"})
    monkeypatch.setenv("IMAP_HOST", "fake.test")
    monkeypatch.setenv("IMAP_USER", "fake")
    monkeypatch.setenv("IMAP_PASSWORD", "fake")
    monkeypatch.setattr("app.mailbox.imaplib.IMAP4_SSL", lambda *args, **kwargs: fake)
    box.sync()
    jobs = store.list_messages()
    assert len(jobs) == 2
    assert jobs[0]["status"] == "review"
    assert jobs[0]["error"] == "mail_parse_or_size_error"
    assert jobs[1]["status"] == "pending"
    assert box.state("imap_cursor")["uid"] == 2
    assert box.state("imap_health")["last_success"]
    box.sync()
    assert len(store.list_messages()) == 2


def test_imap_active_lease_prevents_second_sync(system, monkeypatch):
    import time
    from sqlalchemy import insert
    from app.mailbox import IMAPMailbox
    from app.store import mailbox_leases
    store, _ = system
    with store.engine.begin() as connection:
        connection.execute(insert(mailbox_leases).values(key="imap", owner="other", until=time.time() + 300))
    monkeypatch.setattr("app.mailbox.imaplib.IMAP4_SSL", lambda *args, **kwargs: pytest.fail("Lease already held"))
    IMAPMailbox(store).sync()
