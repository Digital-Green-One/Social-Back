# 0016. Email is optional: nothing is sent until credentials exist

**Status:** accepted

## Context
Verification links and "you have unread messages" emails help trust and retention, but an install must run with no mail account, and
a slow or broken mail server must never break sign-up, password reset or any other request.

## Decision
* **On only with credentials.** `EMAIL_ENABLED` is true when `EMAIL_HOST`, `EMAIL_HOST_USER` and `EMAIL_HOST_PASSWORD` are all set
  (or `EMAIL_ENABLED=true` for a local mail catcher; `false` forces it off). Without them `send_email()` returns `False` and does
  nothing; the password-reset mail keeps being printed to the terminal in development exactly as before. Tests force it off so the
  suite does not depend on the environment.
* **One sender, never raises.** `apps/core/mail.py::send_email` catches every failure, logs a warning and returns `False`. Callers
  carry on; a sign-up or reset request never fails, or answers differently, because an inbox is unreachable.
* **The app adapts.** `Me.can_verify_email` tells the web app whether email works; when it does not, no banner, no Email settings,
  nobody is asked to do something impossible. Resending a link says plainly that email is not set up.
* **Verification** is a signed token (`django.core.signing`, 3 days, carries the address) in a link to `/verify-email?token=`; nothing is
  stored. Once email is on, a verified address is required to **create a listing** (the place fake accounts cost people money);
  nothing else is gated. The migration marked every existing account verified so switching email on locks nobody out.
* **Digests, not one email per event.** `manage.py send_notification_emails` (cron, or the compose `mailer` service every 5 minutes)
  emails each verified person at most once an hour (`EMAIL_DIGEST_MIN_GAP_MINUTES`) about what is *still unread* after
  `EMAIL_DIGEST_GRACE_MINUTES` (10), from the last `EMAIL_DIGEST_WINDOW_HOURS` (24, so switching email on does not flood people with
  old news): unread notifications and unread chat text, grouped by sender, blocked senders and messages from before someone joined a
  group chat excluded, ten lines at most. Sending is marked per notification (`emailed_at`) and per person (`last_digest_at`) only
  after the mail server accepted it, so a failed run is simply retried.
* **Unsubscribe** is a signed link in every digest (and a `List-Unsubscribe` header) to a page that asks, then calls
  `POST /auth/unsubscribe/`; opening the link changes nothing, because mail scanners and link previews open links. It can also be
  switched in Settings (`email_notifications`).
* Resending a verification link is throttled (`EMAIL_THROTTLE`, 5 an hour).

## Consequences
* Switching email on later is: set the three variables, restart, run the `mailer` service. No code change, no data fix.
* Plain-text emails only, no per-kind preferences, no bounce or complaint handling, no change-of-address flow (the address cannot be
  changed today). A provider with feedback loops is the next step if volume grows.
* Digests are not real time (about 10 to 15 minutes late by design); live delivery stays the WebSocket's job.
