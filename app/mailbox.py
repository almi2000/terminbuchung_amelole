"""IMAP polling with durable cursor and a renewable cross-process lease."""
import base64
import email
import imaplib
import os
import re
import time
import uuid
from email import policy
from email.utils import parseaddr

from sqlalchemy import insert, select, update
from sqlalchemy.exc import IntegrityError

from app.models import Attachment, Incoming
from app.store import settings, messages


class IMAPMailbox:
    def __init__(self, store):
        self.store = store

    def state(self, key):
        with self.store.engine.connect() as c:
            return c.execute(select(settings.c.value).where(settings.c.key == key)).scalar_one_or_none()

    def set_state(self, key, value):
        with self.store.engine.begin() as c:
            changed = c.execute(update(settings).where(settings.c.key == key).values(value=value))
            if not changed.rowcount:
                c.execute(insert(settings).values(key=key, value=value))

    def sync(self):
        # Lease uses the same atomic compare-and-set pattern as processing jobs.
        # A dedicated Float/Text table avoids JSON equality requirements on PG.
        from app.store import mailbox_leases
        owner = str(uuid.uuid4())
        try:
            with self.store.engine.begin() as c:
                c.execute(insert(mailbox_leases).values(key="imap", owner="", until=0))
        except IntegrityError:
            pass
        with self.store.engine.begin() as c:
            claimed = c.execute(update(mailbox_leases).where(mailbox_leases.c.key == "imap",
                mailbox_leases.c.until < time.time()).values(owner=owner, until=time.time() + 300))
        if not claimed.rowcount:
            return
        try:
            self._sync(owner)
            self.set_state("imap_health", {"last_success": time.time(), "error": None})
        except Exception as exc:
            self.set_state("imap_health", {"last_success": (self.state("imap_health") or {}).get("last_success"),
                "error": type(exc).__name__})
            raise
        finally:
            with self.store.engine.begin() as c:
                c.execute(update(mailbox_leases).where(mailbox_leases.c.key == "imap",
                    mailbox_leases.c.owner == owner).values(until=0))

    def renew(self, owner):
        from app.store import mailbox_leases
        with self.store.engine.begin() as c:
            changed = c.execute(update(mailbox_leases).where(mailbox_leases.c.key == "imap",
                mailbox_leases.c.owner == owner, mailbox_leases.c.until > time.time()).values(until=time.time() + 300))
            if not changed.rowcount:
                raise RuntimeError("imap_lease_lost")

    def _sync(self, owner):
        with imaplib.IMAP4_SSL(os.environ["IMAP_HOST"], int(os.getenv("IMAP_PORT", "993")), timeout=30) as client:
            client.login(os.environ["IMAP_USER"], os.environ["IMAP_PASSWORD"])
            status, _ = client.select(os.getenv("IMAP_FOLDER", "INBOX"), readonly=True)
            if status != "OK":
                raise RuntimeError("imap_select_failed")
            validity = client.response("UIDVALIDITY")[1][0].decode()
            state = self.state("imap_cursor")
            if state is None:
                status, data = client.uid("search", None, "ALL")
                if status != "OK":
                    raise RuntimeError("imap_search_failed")
                last = max([int(x) for x in data[0].split()], default=0)
                self.renew(owner)
                self.set_state("imap_cursor", {"validity": validity, "uid": last})
                return
            if state["validity"] != validity:
                raise RuntimeError("imap_uidvalidity_changed_requires_review")
            status, data = client.uid("search", None, f'UID {state["uid"] + 1}:*')
            if status != "OK":
                raise RuntimeError("imap_search_failed")
            for uid in sorted(int(x) for x in data[0].split() if int(x) > state["uid"])[:20]:
                self.renew(owner)
                status, parts = client.uid("fetch", str(uid), "(BODY.PEEK[])")
                if status != "OK":
                    raise RuntimeError("imap_fetch_failed")
                raw = next(p[1] for p in parts if isinstance(p, tuple))
                identity = f"imap:{validity}:{uid}"
                try:
                    if len(raw) > 25_000_000:
                        raise ValueError("mail_too_large")
                    incoming = parse_message(raw, identity)
                    error = None
                except Exception:
                    # Preserve an explicit review record and unblock later mail.
                    # Oversized originals stay on the mailbox and can be fetched by UID.
                    incoming = Incoming(provider_id=identity, message_id=identity, sender="unparsed",
                        subject="E-Mail manuell prüfen", body=f"Original im Postfach. UID {uid}, UIDVALIDITY {validity}.",
                        original_base64=base64.b64encode(raw).decode() if len(raw) <= 25_000_000 else None)
                    error = "mail_parse_or_size_error"
                self.renew(owner)
                message_id = self.store.ingest(incoming, status="review" if error else "pending", error=error)
                with self.store.engine.begin() as c:
                    if error:
                        c.execute(update(messages).where(messages.c.id == message_id,
                            messages.c.status == "pending").values(status="review", error=error))
                    c.execute(update(settings).where(settings.c.key == "imap_cursor").values(value={"validity": validity, "uid": uid}))


def parse_message(raw, identity):
    mail = email.message_from_bytes(raw, policy=policy.default)
    body, attachments = [], []
    for part in mail.walk():
        if part.is_multipart():
            continue
        if part.get_content_disposition() == "attachment" or part.get_filename():
            attachments.append(Attachment(name=part.get_filename() or "attachment",
                content_type=part.get_content_type(),
                data_base64=base64.b64encode(part.get_payload(decode=True) or b"").decode()))
        elif part.get_content_type() == "text/plain":
            body.append(part.get_content())
    if not body:
        raise ValueError("mail_without_plaintext_requires_review")
    references = re.findall(r"<[^>]+>", str(mail.get("References", "")) + " " + str(mail.get("In-Reply-To", "")))
    return Incoming(provider_id=identity, message_id=str(mail.get("Message-ID") or identity),
        references=references[-50:], sender=parseaddr(str(mail.get("From", "")))[1],
        subject=str(mail.get("Subject", "")), body="\n".join(body) or "[Keine Textfassung vorhanden. Bitte Originalnachricht prüfen.]",
        original_base64=base64.b64encode(raw).decode(), attachments=attachments)
