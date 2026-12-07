"""CI-only smoke check against an isolated PostgreSQL database."""
import os
from concurrent.futures import ThreadPoolExecutor

import pytest

from app.adapters import DemoModel, DemoTickets
from app.models import Incoming
from app.service import Processor
from app.store import Store


@pytest.mark.skipif(not os.getenv("TEST_POSTGRES_URL"), reason="PostgreSQL URL not supplied")
def test_postgres_parallel_start_and_worker():
    url = os.environ["TEST_POSTGRES_URL"]
    with ThreadPoolExecutor(max_workers=4) as pool:
        stores = list(pool.map(lambda _: Store(url), range(4)))
    store = stores[0]
    ticket = DemoTickets(store)
    mail = Incoming(provider_id="pg-smoke", message_id="pg-smoke", sender="mieter@example.test", subject="Wasser", body="Schaden")
    with ThreadPoolExecutor(max_workers=4) as pool:
        ids = list(pool.map(lambda _: store.ingest(mail), range(8)))
    assert len(set(ids)) == 1
    Processor(store, ticket, DemoModel()).run_once()
    assert store.list_messages()[0]["status"] == "done"
    assert len(ticket.candidates("", "")) == 1
    for item in stores:
        item.engine.dispose()
