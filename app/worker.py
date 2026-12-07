import logging
import os
import time

from app.api import components
from app.mailbox import IMAPMailbox
from app.service import Processor

logging.basicConfig(level=logging.INFO)


def main():
    store, ticket, model = components()
    processor = Processor(store, ticket, model)
    mailbox = IMAPMailbox(store) if os.getenv("IMAP_HOST") else None
    next_sync = 0
    while True:
        if mailbox and time.time() >= next_sync:
            try:
                mailbox.sync()
            except Exception as exc:
                logging.error("mailbox_sync_failed type=%s", type(exc).__name__)
            next_sync = time.time() + 30
        try:
            worked = processor.run_once()
        except Exception as exc:
            logging.error("worker_iteration_failed type=%s", type(exc).__name__)
            worked = False
        if not worked:
            time.sleep(1)


if __name__ == "__main__":
    main()
