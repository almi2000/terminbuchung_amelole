import time
from pydantic import ValidationError

from app.adapters import NeedsReview
from app.models import Incoming, Proposal


class Processor:
    def __init__(self, store, ticket, model):
        self.store, self.ticket, self.model = store, ticket, model

    def run_once(self):
        if self.store.paused():
            return False
        job = self.store.claim()
        if not job:
            return False
        try:
            mail = Incoming.model_validate(job["payload"])
            if job["plan"]:
                plan = Proposal.model_validate(job["plan"])
            else:
                linked = self.store.linked(mail.references)
                candidates = self.ticket.candidates(mail.sender, mail.subject)
                known = {str(t["id"]) for t in candidates}
                for identity in linked:
                    if identity not in known:
                        candidates.append(self.ticket.get(identity))
                        known.add(identity)
                plan = self.model.propose(mail, candidates, linked)
                for concern in plan.concerns:
                    if concern.disposition == "existing" and concern.ticket_id not in known:
                        raise NeedsReview("unknown_ticket")
                    if concern.disposition != "existing" and concern.ticket_id:
                        raise NeedsReview("invalid_ticket_selection")
                # Persist once, so retries never ask the model for a new action.
                self.store.save(job, plan=plan.model_dump())
            if any(c.disposition == "review" for c in plan.concerns):
                raise NeedsReview("ambiguous_assignment")
            for index, concern in enumerate(plan.concerns):
                key = f'{job["id"]}:{index}'
                if self.store.action(key):
                    continue
                if self.store.paused():
                    self.store.save(job, status="pending", lease_until=None, owner=None)
                    return True
                # Renew/check lease before making a bounded external request.
                self.store.save(job, lease_until=time.time() + 300)
                result = self.ticket.apply(key, {"message": mail.model_dump(), "concern": concern.model_dump()})
                self.store.record(key, job["id"], result["ticket_id"], result)
            self.store.save(job, status="done", lease_until=None, owner=None, error=None)
        except NeedsReview as exc:
            self.store.save(job, status="review", error=str(exc), lease_until=None, owner=None)
        except Exception as exc:
            # Never log exception text containing email content or HTTP credentials.
            status = "failed" if job["attempts"] >= 5 else "retry"
            if isinstance(exc, ValidationError):
                status = "review"
            self.store.save(job, status=status, error=type(exc).__name__,
                due=time.time() + min(300, 2 ** job["attempts"]), lease_until=None, owner=None)
        return True
