import asyncio
from urllib.parse import parse_qs

import httpx
import pytest
from app.modules.governance.billing import stripe_link
from fastapi import HTTPException

CUSTOMER = "cus_Test123456"
URL = "https://billing.stripe.com/p/session?secret=portal_token"
KEY = "rk_test_0123456789abcdefghijklmn"


def call(responder):
    return asyncio.run(
        stripe_link(
            KEY,
            CUSTOMER,
            "https://agentforge.example/workflows",
            "idempotency",
            transport=httpx.MockTransport(responder),
        )
    )


def test_stripe_session_hosts_and_customer_are_pinned():
    def responder(request):
        assert request.url == "https://api.stripe.com/v1/billing_portal/sessions"
        assert request.headers["Authorization"].startswith("Basic ")
        assert request.headers["Idempotency-Key"] == "idempotency"
        assert parse_qs(request.content.decode()) == {
            "customer": [CUSTOMER],
            "return_url": ["https://agentforge.example/workflows"],
        }
        return httpx.Response(
            200, json={"object": "billing_portal.session", "customer": CUSTOMER, "url": URL}
        )

    assert call(responder).url == URL


@pytest.mark.parametrize(
    "customer,url",
    [
        ("cus_Other1234", URL),
        (CUSTOMER, "https://billing.stripe.com.attacker.test/p/session?secret=test"),
        (CUSTOMER, "https://user@billing.stripe.com/p/session?secret=test"),
        (CUSTOMER, "https://billing.stripe.com/p/session?secret=first&secret=second"),
    ],
)
def test_invalid_provider_response_fails_closed(customer, url):
    with pytest.raises(HTTPException) as error:
        call(
            lambda _: httpx.Response(
                200, json={"object": "billing_portal.session", "customer": customer, "url": url}
            )
        )
    assert error.value.status_code == 503
    assert "secret=" not in error.value.detail


def test_stripe_timeout_is_safe():
    def responder(request):
        raise httpx.ReadTimeout(KEY, request=request)

    with pytest.raises(HTTPException) as error:
        call(responder)
    assert error.value.status_code == 503
    assert KEY not in error.value.detail
