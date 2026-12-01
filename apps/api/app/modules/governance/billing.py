"""Optional Stripe-hosted billing management with operator-controlled customer binding."""

import asyncio
import json
from typing import Literal
from urllib.parse import parse_qs, urlsplit

import httpx
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.core.contracts import Contract
from app.modules.identity.routes import IdempotencyKey, audit
from app.modules.workflows.lifecycle_routes import MUTATION, Reader
from app.security.identity import DB, auth_settings, digest

router = APIRouter(tags=["governance"])


class BillingLink(Contract):
    url: str


class StripeSession(BaseModel):
    model_config = ConfigDict(strict=True, extra="ignore")
    object: Literal["billing_portal.session"]
    customer: str = Field(max_length=104)
    url: str = Field(min_length=1, max_length=4096)


async def stripe_link(
    key: str,
    customer: str,
    return_url: str,
    idempotency: str,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> BillingLink:
    try:
        async with (
            asyncio.timeout(5),
            httpx.AsyncClient(
                timeout=4, follow_redirects=False, trust_env=False, transport=transport
            ) as client,
        ):
            async with client.stream(
                "POST",
                "https://api.stripe.com/v1/billing_portal/sessions",
                auth=(key, ""),
                headers={
                    "Idempotency-Key": idempotency,
                    "Stripe-Version": "2026-11-18.endive",
                    "Accept-Encoding": "identity",
                },
                data={"customer": customer, "return_url": return_url},
            ) as response:
                response.raise_for_status()
                if response.headers.get("content-encoding", "identity") != "identity":
                    raise ValueError("Unexpected provider encoding")
                payload = bytearray()
                async for chunk in response.aiter_bytes(chunk_size=4096):
                    payload.extend(chunk)
                    if len(payload) > 16384:
                        raise ValueError("Provider response exceeds size limit")
                session = StripeSession.model_validate(json.loads(payload))
        parsed = urlsplit(session.url)
        query = parse_qs(parsed.query, max_num_fields=1, strict_parsing=True)
        if (
            session.customer != customer
            or parsed.scheme != "https"
            or parsed.netloc != "billing.stripe.com"
            or parsed.path != "/p/session"
            or parsed.fragment
            or len(query.get("secret", [])) != 1
            or any(ord(char) <= 32 or ord(char) >= 127 for char in session.url)
        ):
            raise ValueError("Unexpected portal session")
        return BillingLink(url=session.url)
    except (ValueError, ValidationError, RecursionError, httpx.HTTPError, TimeoutError) as exc:
        raise HTTPException(503) from exc


@router.post(
    "/organizations/{organization_id}/billing/portal",
    dependencies=MUTATION,
    operation_id="createBillingPortalSession",
    status_code=201,
)
async def open_portal(
    key: IdempotencyKey,
    access: Reader,
    db: DB,
    request: Request,
) -> BillingLink:
    if access.role != "owner":
        raise HTTPException(403)
    settings = auth_settings(request)
    customer = settings.stripe_customers.get(access.organization_id)
    secret = settings.stripe_portal_key
    if customer is None or secret is None:
        raise HTTPException(404)
    link = await stripe_link(
        secret.get_secret_value(),
        customer,
        settings.public_origin + "/workflows",
        digest(f"billing-portal:{access.organization_id}:{access.actor.id}:{key}"),
    )
    audit(
        db, access.actor, "billing.portal_created", access.organization_id, access.organization_id
    )
    return link
