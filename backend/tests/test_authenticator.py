"""The authenticator app at sign-in (1.30): set up at the first sign-in, then its code every time."""

import base64
import re

import pytest
from django.contrib.auth import get_user_model
from django.core import mail
from rest_framework.test import APIClient

from apps.accounts import totp
from apps.accounts.models import AccountSecurity, SecuritySettings

from .conftest import PASSWORD


def secret_of(qr_key: str) -> str:
    return qr_key.replace(" ", "")


def code_now(secret: str, offset_steps: int = 0) -> str:
    return totp._code(secret, totp.now_step() + offset_steps)


def login(client, username="ict.team"):
    return client.post("/api/auth/login/", {"username": username, "password": PASSWORD})


@pytest.fixture
def app_on(seeded):
    SecuritySettings.objects.update_or_create(pk=1, defaults={"totp_enabled": True, "mfa_email_enabled": False})


def test_rfc6238_reference_codes():
    secret = base64.b32encode(b"12345678901234567890").decode().rstrip("=")
    # RFC 6238, SHA-1: the last six digits of 94287082, 07081804 and 14050471.
    assert totp._code(secret, 59 // 30) == "287082"
    assert totp._code(secret, 1111111109 // 30) == "081804"
    assert totp._code(secret, 1111111111 // 30) == "050471"
    assert totp.match(secret, "287082", 0, at=59) == 1
    assert totp.match(secret, "287082", 1, at=59) is None  # a step already used


def test_off_by_default_and_the_sign_in_page_says_which_steps_are_on(seeded):
    assert SecuritySettings.current().totp_enabled is False
    assert APIClient().get("/api/auth/csrf/").json()["mfa_app"] is False
    r = login(APIClient())
    assert r.status_code == 200 and r.json()["username"] == "ict.team"


def test_first_sign_in_sets_the_app_up_then_its_code_is_asked(app_on):
    c = APIClient()
    r = login(c)
    body = r.json()
    assert r.status_code == 200 and body["method"] == "enroll" and body["qr"].startswith("data:image/svg+xml")
    secret = secret_of(body["key"])
    # Not signed in until the first code is right.
    assert c.get("/api/auth/me/").status_code in (401, 403)
    assert (
        c.post("/api/auth/login/verify/", {"code": "000000" if code_now(secret) != "000000" else "111111"}).status_code
        == 400
    )
    r = c.post("/api/auth/login/verify/", {"code": code_now(secret)})
    assert r.status_code == 200 and r.json()["username"] == "ict.team"
    sec = AccountSecurity.objects.get(user__username="ict.team")
    assert sec.totp_confirmed_at and secret not in sec.totp_secret_enc  # stored encrypted

    # Next sign-in: only the app's code, a new one (the step just used is refused).
    c2 = APIClient()
    assert login(c2).json() == {"mfa_required": True, "method": "app"}
    used = code_now(secret)
    assert c2.post("/api/auth/login/verify/", {"code": used}).status_code == 400
    r = c2.post("/api/auth/login/verify/", {"code": code_now(secret, 1)})
    assert r.status_code == 200


def test_five_wrong_app_codes_end_the_attempt(app_on):
    c = APIClient()
    login(c)
    for _ in range(5):
        r = c.post("/api/auth/login/verify/", {"code": "123456"})
    assert r.json()["code"] == "too_many"
    assert c.post("/api/auth/login/verify/", {"code": "123456"}).json()["code"] in ("expired", "too_many")


def test_with_the_email_code_too_the_email_comes_first_then_the_app(app_on, settings):
    settings.EMAIL_CONFIGURED = True
    SecuritySettings.objects.filter(pk=1).update(mfa_email_enabled=True)
    get_user_model().objects.filter(username="ict.team").update(email="ict@al-ayuni.example")
    c = APIClient()
    r = login(c)
    assert r.json()["method"] == "email"
    code = re.search(r"\b(\d{6})\b", mail.outbox[-1].body).group(1)
    r = c.post("/api/auth/login/verify/", {"code": code})
    assert r.status_code == 200 and r.json()["method"] == "enroll"
    r = c.post("/api/auth/login/verify/", {"code": code_now(secret_of(r.json()["key"]))})
    assert r.status_code == 200 and r.json()["username"] == "ict.team"


def test_settings_switch_needs_the_administrators_own_app(client_for):
    admin = client_for("admin")
    r = admin.patch("/api/auth/settings/", {"totp_enabled": True}, format="json")
    assert r.status_code == 400 and "authenticator" in str(r.json()).lower()
    info = admin.post("/api/auth/authenticator/").json()
    secret = secret_of(info["key"])
    assert (
        admin.post(
            "/api/auth/authenticator/confirm/", {"code": "000000" if code_now(secret) != "000000" else "1"}
        ).status_code
        == 400
    )
    assert admin.post("/api/auth/authenticator/confirm/", {"code": code_now(secret)}).status_code == 200
    assert admin.get("/api/auth/authenticator/").json()["set_up"] is True
    r = admin.patch("/api/auth/settings/", {"totp_enabled": True}, format="json")
    assert r.status_code == 200 and r.json()["totp_enabled"] is True and r.json()["users_without_app"] >= 1
    assert APIClient().get("/api/auth/csrf/").json()["mfa_app"] is True


def test_an_administrator_resets_a_lost_phone(app_on, client_for):
    user = get_user_model().objects.get(username="ict.team")
    totp.save_app(user, totp.new_secret(), totp.now_step())
    admin = client_for("admin")
    row = admin.post(f"/api/auth/users/{user.pk}/reset-authenticator/").json()
    assert row["authenticator"] is False
    assert login(APIClient()).json()["method"] == "enroll"
    assert client_for("ict.team").post(f"/api/auth/users/{user.pk}/reset-authenticator/").status_code == 403


def test_a_code_from_the_previous_step_is_still_accepted(app_on):
    user = get_user_model().objects.get(username="ict.team")
    secret = totp.new_secret()
    totp.save_app(user, secret, 0)
    c = APIClient()
    login(c)
    assert c.post("/api/auth/login/verify/", {"code": code_now(secret, -1)}).status_code == 200
