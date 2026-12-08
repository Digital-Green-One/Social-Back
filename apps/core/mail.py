"""The one place the server sends email.

Email is optional. Without credentials (EMAIL_HOST, EMAIL_HOST_USER, EMAIL_HOST_PASSWORD, see config/settings.py) `send_email`
sends nothing and says so by returning False, and every caller carries on, so the whole app works with no email set up.
When credentials are added later, sending starts with no code change.

A failure to send (a wrong password, the provider being down) is logged and returned as False. It never raises into the request
that asked: a sign-up or a password-reset request must not fail, or look different, because an inbox is unreachable."""
import logging

from django.conf import settings
from django.core.mail import EmailMultiAlternatives

log = logging.getLogger('apps.mail')


def mail_enabled():
    return bool(settings.EMAIL_ENABLED)


def send_email(to, subject, body, headers=None, require_enabled=True):
    """Send a plain-text email to one address. Returns True if it was handed to the mail server, else False.
    `require_enabled=False` is for the one message that has always been printed in development (password reset): it goes
    through whatever backend is configured, the console included."""
    if require_enabled and not mail_enabled():
        log.debug('email not set up: not sending "%s"', subject)
        return False
    try:
        msg = EmailMultiAlternatives(subject, body, settings.DEFAULT_FROM_EMAIL, [to], headers=headers or {})
        msg.send()
        return True
    except Exception:  # noqa: BLE001 - any mail-server problem: log it, never break the request
        log.warning('sending email "%s" failed', subject, exc_info=True)
        return False
