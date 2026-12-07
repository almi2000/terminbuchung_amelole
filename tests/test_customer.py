"""Acceptance journeys from the perspective of a property-management operator."""
import base64

import pytest
from fastapi.testclient import TestClient

from app.adapters import DemoModel, DemoTickets
from app.api import create_app
from app.store import Store

TOKEN = "customer-test-token-with-sufficient-length"


@pytest.fixture
def customer(tmp_path):
    store = Store(f"sqlite:///{tmp_path}/customer.db")
    app = create_app(store, DemoTickets(store), DemoModel(), TOKEN, demo=True)
    with TestClient(app, headers={"Authorization": f"Bearer {TOKEN}"}) as client:
        yield client
    store.engine.dispose()


def send(client, number, subject="Wasser im Bad", **changes):
    message = {
        "provider_id": f"provider-{number}",
        "message_id": f"<mail-{number}@mieter.test>",
        "sender": "mieter@example.test",
        "subject": subject,
        "body": "In Wohnung 3 tropft Wasser von der Decke.",
    }
    message.update(changes)
    response = client.post("/messages", json=message)
    assert response.status_code == 202, response.text
    return response.json()["id"]


def process(client):
    response = client.post("/demo/process")
    assert response.status_code == 200, response.text
    return response.json()["processed"]


def test_customer_damage_followup_and_photo(customer):
    identity = send(customer, 1)
    assert process(customer)
    photo = base64.b64encode(b"synthetic-photo-content").decode()
    send(customer, 2, references=["<mail-1@mieter.test>"], body="Hier das Foto vom Schaden.",
         attachments=[{"name": "bad.jpg", "content_type": "image/jpeg", "data_base64": photo}])
    assert process(customer)
    ticket, = customer.get("/demo/tickets").json()
    assert len(ticket["items"]) == 2
    assert ticket["items"][1]["message"]["attachments"][0]["data_base64"] == photo
    assert ticket["items"][0]["urgent"] is True
    assert ticket["items"][0]["draft"]
    message = next(m for m in customer.get("/messages").json() if m["id"] == identity)
    assert message["status"] == "done"


def test_customer_manual_takeover_keeps_new_information(customer):
    send(customer, 1)
    process(customer)
    ticket, = customer.get("/demo/tickets").json()
    response = customer.put(f'/demo/tickets/{ticket["id"]}/takeover')
    assert response.status_code == 200
    send(customer, 2, references=["<mail-1@mieter.test>"], body="Der Hausmeister kommt morgen.")
    process(customer)
    ticket, = customer.get("/demo/tickets").json()
    assert ticket["manual"] is True
    assert len(ticket["items"]) == 2
    assert ticket["items"][1]["draft"] == ""
    assert "Hausmeister" in ticket["items"][1]["message"]["body"]


def test_customer_ambiguous_case_can_be_resolved(customer):
    identity = send(customer, 1, subject="Unklar welches Haus betroffen ist")
    process(customer)
    assert customer.get("/demo/tickets").json() == []
    message, = customer.get("/messages").json()
    assert message["status"] == "review"
    plan = {"concerns": [{"summary": "Wasserschaden in Haus A, Wohnung 3", "disposition": "new",
                          "draft": "Wir haben den Vorgang aufgenommen.", "urgent": True}]}
    response = customer.post(f"/messages/{identity}/resolve", json={"plan": plan})
    assert response.status_code == 200, response.text
    process(customer)
    ticket, = customer.get("/demo/tickets").json()
    assert ticket["summary"] == "Wasserschaden in Haus A, Wohnung 3"


def test_customer_multiple_concerns_and_ambiguous_reply(customer):
    send(customer, 1, subject="Heizung ausgefallen;Haustür schließt nicht")
    process(customer)
    tickets = customer.get("/demo/tickets").json()
    assert len(tickets) == 2
    assert {t["summary"] for t in tickets} == {"Heizung ausgefallen", "Haustür schließt nicht"}
    identity = send(customer, 2, subject="Es geht noch immer nicht", references=["<mail-1@mieter.test>"])
    process(customer)
    message = next(m for m in customer.get("/messages").json() if m["id"] == identity)
    assert message["status"] == "review"
    assert all(len(t["items"]) == 1 for t in customer.get("/demo/tickets").json())
    response = customer.post(f"/messages/{identity}/resolve", json={"plan": {"concerns": [{
        "summary": "Nachfrage zur Heizung", "disposition": "existing", "ticket_id": tickets[0]["id"]}]}})
    assert response.status_code == 200, response.text
    process(customer)
    assert sorted(len(t["items"]) for t in customer.get("/demo/tickets").json()) == [1, 2]


def test_customer_pause_retains_incoming_and_resumes(customer):
    assert customer.put("/pause", json={"paused": True}).status_code == 200
    identity = send(customer, 1)
    assert process(customer) is False
    assert customer.get("/demo/tickets").json() == []
    message, = customer.get("/messages").json()
    assert message["id"] == identity and message["status"] == "pending"
    assert customer.put("/pause", json={"paused": False}).status_code == 200
    assert process(customer)
    assert len(customer.get("/demo/tickets").json()) == 1


def test_customer_duplicate_delivery_is_visible_once(customer):
    first = send(customer, 1)
    assert send(customer, 1) == first
    assert process(customer)
    assert process(customer) is False
    assert len(customer.get("/messages").json()) == 1
    ticket, = customer.get("/demo/tickets").json()
    assert len(ticket["items"]) == 1
