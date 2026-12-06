"""New tenants are told how to get in (found live 2026-12-06).

The company welcome only said "ready to use": nobody knew a separate set-password email was on its way (it went to a
mistyped admin address), or what to do without it. The welcome now names the admin's address and the "Forgot
password?" fallback, with a sign-in button; the activation email says what to do once its link has expired. And the
Entra adapter's Graph error log no longer carries email addresses.
"""

from unittest.mock import patch

import pytest

from services.notification import service as notify
from services.tenant_management import tenants
from shared.providers.azure.entra import _redact

BRANDING = {"display_name": "Acme Cargo"}


def test_the_company_welcome_names_the_admin_and_the_fallback() -> None:
    data = {"company_name": "Acme Cargo", "admin_email": "admin@acme.example", "login_link": "https://app.example/login"}
    page = notify.render_email_html(BRANDING, "tenant_onboarded", "Acme Cargo", data)
    assert "admin@acme.example" in page
    assert "Administrator" in page  # the row's label (its apostrophe may be HTML-escaped)
    assert "Forgot password?" in page and "spam" in page and "48 hours" in page
    assert 'href="https://app.example/login"' in page
    assert "how to sign in" in notify.email_subject("tenant_onboarded", BRANDING, data)


def test_the_chinese_welcome_says_the_same() -> None:
    data = {"company_name": "Acme Cargo", "admin_email": "admin@acme.example"}
    page = notify.render_email_html(BRANDING, "tenant_onboarded", "Acme Cargo", data, locale="zh")
    assert "Forgot password?" in page and "垃圾邮件" in page


def test_the_activation_email_says_what_to_do_once_the_link_expires() -> None:
    data = {"company_name": "Acme Cargo", "activation_link": "https://app.example/activate/t"}
    for locale in ("en", "zh"):
        page = notify.render_email_html(BRANDING, "account_activation", "Ada", data, locale=locale)
        assert "Forgot password?" in page


def test_the_welcome_carries_the_admin_address_and_a_sign_in_link() -> None:
    with patch.dict("os.environ", {"APP_BASE_URL": "https://app.example"}):
        data = tenants._onboarded_template_data("Acme Cargo", "admin@acme.example")
    assert data["admin_email"] == "admin@acme.example"
    assert data["login_link"].startswith("https://app.example")


def test_without_an_app_url_the_welcome_still_goes_without_the_button(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("APP_BASE_URL", "ENTRA_REDIRECT_URI"):
        monkeypatch.delenv(name, raising=False)
    data = tenants._onboarded_template_data("Acme Cargo", "admin@acme.example")
    assert "login_link" not in data and data["admin_email"] == "admin@acme.example"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("/users/ifexalex%40gmaila.com", "/users/<email>"),
        ('{"message":"Resource \'a.b@c.com\' does not exist"}', '{"message":"Resource \'<email>\' does not exist"}'),
        ("/users/de2d2091-5dc7-4c26-a122-e2becc220727", "/users/de2d2091-5dc7-4c26-a122-e2becc220727"),
    ],
)
def test_graph_errors_are_logged_without_email_addresses(text: str, expected: str) -> None:
    assert _redact(text) == expected
