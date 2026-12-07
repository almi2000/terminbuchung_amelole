import os
import secrets
from typing import Annotated

from fastapi import Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel
from sqlalchemy import select, update

from app.adapters import Bedrock, DemoModel, DemoTickets, TicketHTTP
from app.models import Incoming, Proposal
from app.mailbox import IMAPMailbox
from app.service import Processor
from app.store import Store, messages, tickets


class Pause(BaseModel):
    paused: bool


class Resolution(BaseModel):
    plan: Proposal


def components():
    store = Store(os.getenv("DATABASE_URL", "sqlite:///assistant.db"))
    mode = os.getenv("APP_MODE", "demo")
    if mode == "demo":
        ticket, model = DemoTickets(store), DemoModel()
    elif mode == "live":
        ticket = TicketHTTP(os.environ["TICKET_API_BASE_URL"], os.environ["TICKET_API_TOKEN"])
        model = Bedrock(os.environ["BEDROCK_MODEL_ID"], os.environ["AWS_REGION"])
    else:
        raise ValueError("APP_MODE must be demo or live")
    return store, ticket, model


def create_app(store=None, ticket=None, model=None, token=None, demo=None):
    token = token or os.getenv("ASSISTANT_API_TOKEN")
    if not token or len(token) < 24:
        raise ValueError("ASSISTANT_API_TOKEN requires at least 24 characters")
    if store is None:
        store, ticket, model = components()
    demo = os.getenv("APP_MODE", "demo") == "demo" if demo is None else demo

    def authorize(authorization: Annotated[str | None, Header()] = None):
        if not secrets.compare_digest(authorization or "", "Bearer " + token):
            raise HTTPException(401, "Authentication required")

    api = FastAPI(title="Hausverwaltung-Assistent", dependencies=[Depends(authorize)])
    api.state.store = store
    api.state.processor = Processor(store, ticket, model)

    @api.get("/health")
    def health():
        with store.engine.connect() as c:
            c.execute(select(1))
        return {"ok": True, "mode": "demo" if demo else "live", "paused": store.paused(), "mailbox": IMAPMailbox(store).state("imap_health")}

    @api.post("/messages", status_code=202)
    def ingest(mail: Incoming):
        return {"id": store.ingest(mail)}

    @api.get("/messages")
    def inbox():
        return store.list_messages()

    @api.put("/pause")
    def pause(body: Pause):
        store.pause(body.paused)
        return {"paused": body.paused}

    @api.post("/messages/{identity}/retry")
    def retry(identity: str):
        import time
        with store.engine.begin() as c:
            changed = c.execute(update(messages).where(messages.c.id == identity,
                messages.c.status.in_(["failed", "retry"])).values(status="pending", attempts=0,
                    due=time.time(), lease_until=None, owner=None, error=None))
        if changed.rowcount != 1:
            raise HTTPException(409, "Message is not retryable")
        return {"status": "pending"}

    @api.post("/messages/{identity}/resolve")
    def resolve(identity: str, body: Resolution):
        import time
        for concern in body.plan.concerns:
            if concern.disposition == "review" or (concern.disposition == "new" and concern.ticket_id):
                raise HTTPException(422, "Resolve every concern as new or existing")
            if concern.disposition == "existing":
                if not concern.ticket_id:
                    raise HTTPException(422, "Existing ticket requires ID")
                try:
                    ticket.get(concern.ticket_id)
                except Exception:
                    raise HTTPException(422, "Ticket could not be verified")
        # Never rewrite a plan after any external action could have taken place.
        from app.store import actions
        with store.engine.begin() as c:
            row = c.execute(select(messages).where(messages.c.id == identity)).mappings().first()
            if not row or row["status"] != "review":
                raise HTTPException(409, "Message is not awaiting review")
            executed = c.execute(select(actions.c.key).where(actions.c.message == identity)).first()
            if executed or row["error"] not in ("ambiguous_assignment", "unknown_ticket", "invalid_ticket_selection", "ValidationError"):
                raise HTTPException(409, "Requires action reconciliation before changing plan")
            changed = c.execute(update(messages).where(messages.c.id == identity, messages.c.status == "review").values(
                plan=body.plan.model_dump(), status="pending", attempts=0, due=time.time(), error=None,
                owner=None, lease_until=None))
            if changed.rowcount != 1:
                raise HTTPException(409, "Concurrent resolution")
        return {"status": "pending"}

    if demo:
        @api.post("/demo/process")
        def process():
            return {"processed": api.state.processor.run_once()}

        @api.get("/demo/tickets")
        def demo_tickets():
            return ticket.candidates("", "")

        @api.put("/demo/tickets/{identity}/takeover")
        def takeover(identity: str):
            with store.engine.begin() as c:
                changed = c.execute(update(tickets).where(tickets.c.id == identity).values(manual=True))
            if not changed.rowcount:
                raise HTTPException(404, "Ticket missing")
            return {"manual": True}

    return api
