from fastapi.testclient import TestClient
from sqlalchemy import update

from app.adapters import DemoModel, DemoTickets
from app.api import create_app
from app.models import Incoming
from app.service import Processor
from app.store import Store, messages

TOKEN = "test-token-with-at-least-24-characters"


def setup(tmp_path):
    store = Store(f"sqlite:///{tmp_path}/test.db")
    ticket = DemoTickets(store)
    api = create_app(store, ticket, DemoModel(), TOKEN, demo=True)
    return store, ticket, TestClient(api, headers={"Authorization": f"Bearer {TOKEN}"})


def test_roundtrip_and_duplicate(tmp_path):
    store, ticket, client = setup(tmp_path)
    mail = dict(provider_id="1", message_id="<1>", sender="mieter@example.test", subject="Wasser", body="Tropft")
    identity = client.post("/messages", json=mail).json()["id"]
    assert client.post("/messages", json=mail).json()["id"] == identity
    client.post("/demo/process")
    follow = dict(mail, provider_id="2", message_id="<2>", references=["<1>"], attachments=[dict(name="foto.jpg", content_type="image/jpeg", data_base64="aGk=")])
    client.post("/messages", json=follow)
    client.post("/demo/process")
    result = client.get("/demo/tickets").json()
    assert len(result) == 1 and len(result[0]["items"]) == 2
    assert client.get("/messages").json()[0]["actions"][0]["ticket_id"] == result[0]["id"]
    assert result[0]["items"][1]["message"]["attachments"][0]["name"] == "foto.jpg"


def test_timeout_after_commit_is_idempotent(tmp_path):
    store, ticket, client = setup(tmp_path)
    class LostResponse:
        candidates = ticket.candidates
        get = ticket.get
        lost = False
        def apply(self, key, payload):
            result = ticket.apply(key, payload)
            if not self.lost:
                self.lost = True
                raise TimeoutError()
            return result
    store.ingest(Incoming(provider_id="1", message_id="1", sender="mieter", subject="Defekt", body="test"))
    processor = Processor(store, LostResponse(), DemoModel())
    processor.run_once()
    with store.engine.begin() as c:
        c.execute(update(messages).values(due=0))
    processor.run_once()
    assert store.list_messages()[0]["status"] == "done"
    assert len(ticket.candidates("", "")) == 1
    assert len(ticket.candidates("", "")[0]["items"]) == 1


def test_auth(tmp_path):
    _, _, client = setup(tmp_path)
    assert client.get("/messages", headers={"Authorization": "bad"}).status_code == 401
