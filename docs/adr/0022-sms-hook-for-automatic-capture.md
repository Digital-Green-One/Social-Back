# 0022. An SMS hook so nobody pastes payment messages

**Status:** accepted; built and tested (API tests and a browser test). Not yet tried with a real phone or forwarder app.

## Context
Direct payments (ADR 0020) are proved by the seller's own payment SMS, which the seller pastes. That is slow and easy to forget. A phone app
that forwards each received SMS to Hubbly would remove the step. But pasting has a safety property a forwarder lacks: the seller sees where a
message came from. A fake "You have received Tk 5,000..." text sent from an ordinary number is a common scam, and a forwarder sends everything.

## Decision
* **A per-seller key and one endpoint.** `POST /api/fintech/direct/sms-hook/` with the key in the `X-Hubbly-Key` header (never the URL, so it
  stays out of access logs; not `Authorization`, which would be read as a login token). The seller comes from the key, never from the request.
  One key per seller, random (`hbk_` + 32 bytes), shown once, stored only as a sha256. A new key replaces the old; the seller can turn it off.
  Missing, wrong, revoked and inactive-owner all give the same 401. Throttled per key (`SMS_HOOK_THROTTLE`, default 120/min).
* **Only a known sender can settle by itself.** The payload's sender name (`sender`, `from`, `address`) must match `FINTECH_SMS_SENDERS`
  (default `bKash,NAGAD`, compared ignoring case and punctuation; UNVERIFIED defaults: check what your phone shows). A message from any other
  sender (or none) is still recorded (`source=FWDX`) but the matcher's AUTO verdict is downgraded to a suggestion: the seller presses "I received it",
  and it is labelled as the seller's word. The sender name is itself spoofable on some networks, so this removes the common scam, not every one.
* **A phone forwards everything.** Codes, promotions and empty bodies get a quiet 200 and store nothing; message text is never echoed back or
  logged. The same transaction forwarded twice counts once (the existing per-seller unique transaction id). A forwarded record is marked
  `FWD` so it can be told apart from a pasted one.
* **Messages are still matched by the same engine** (claim + amount + number + time), so a forwarded payment cannot settle an order the buyer
  did not claim and pay for.

* **The platform's own phone works the same way** for credit top-ups: staff make a key in Admin > Credits, messages forwarded with it go to the platform's
  payment records (`credits.services.import_forwarded`, registered through `engine.FORWARD_HANDLERS` so fintech never imports credits). The same sender rule applies:
  only a known provider sender credits a top-up by itself; anything else waits for staff ("I saw the money"). The platform's system account cannot log in but may hold a key.

## Not done / follow-ups
* The default sender names and the forwarder apps' payload field names are not verified against real devices.
* Use https in production: the key travels in a header.
