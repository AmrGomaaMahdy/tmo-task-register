"""
Turn the second sign-in step on or off from the server, e.g. when outgoing email stops working, or the
administrators lost their authenticator, and nobody can sign in to change it on the System settings page:

    python manage.py signin_code off            # the email code
    python manage.py signin_code off --app      # the authenticator app
    python manage.py signin_code status
"""

from django.core.management.base import BaseCommand

from apps.accounts.models import SecuritySettings


class Command(BaseCommand):
    help = "Turn the email code (or, with --app, the authenticator app) at sign-in on or off."

    def add_arguments(self, parser):
        parser.add_argument("state", choices=["on", "off", "status"])
        parser.add_argument("--app", action="store_true", help="the authenticator app instead of the email code")

    def handle(self, *args, state, app=False, **opts):
        s = SecuritySettings.current()
        field = "totp_enabled" if app else "mfa_email_enabled"
        if state != "status":
            setattr(s, field, state == "on")
            s.save(update_fields=[field, "updated_at"])
        self.stdout.write(f"Email code at sign-in: {'on' if s.mfa_email_enabled else 'off'}")
        self.stdout.write(f"Authenticator app at sign-in: {'on' if s.totp_enabled else 'off'}")
