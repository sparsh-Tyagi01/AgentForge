"""Bounded provider operations. Every destination and HTTP method is code-owned."""

import base64
import binascii
import json
from datetime import UTC, datetime
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from typing import cast
from urllib.parse import quote

import httpx
from pydantic import JsonValue, ValidationError

from app.core.contracts import Contract
from app.core.observability.instrumentation import async_dependency, provider_status
from app.modules.integrations.actions.contracts import (
    SPECS,
    ActionCredential,
    Comment,
    Draft,
    Mail,
    Message,
    Pull,
    Values,
)
from app.modules.nodes.contracts import JsonObject, NodeFault
from app.security.egress import decode_json, retry_after_seconds

MAX_RESPONSE = 192 * 1024
PAGE_SIZE = 20
MAX_PAGES = 3
DIFF_BUDGET = 36 * 1024


def obj(value: JsonValue) -> JsonObject:
    if not isinstance(value, dict):
        raise NodeFault("HTTP_INVALID_RESPONSE")
    return value


def string(value: JsonValue, limit: int) -> str:
    if not isinstance(value, str) or len(value) > limit:
        raise NodeFault("HTTP_INVALID_RESPONSE")
    return value


def identifier(value: JsonValue) -> str:
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return str(value)
    if (
        isinstance(value, str)
        and 1 <= len(value) <= 128
        and value.isascii()
        and all(ch.isalnum() or ch in "_-." for ch in value)
    ):
        return value
    raise NodeFault("HTTP_INVALID_RESPONSE")


class ProviderClient:
    def __init__(self, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.transport = transport

    @async_dependency("tool.provider")
    async def request(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str],
        params: dict[str, str] | None = None,
        body: JsonObject | None = None,
    ) -> tuple[JsonValue, bool]:
        # Direct transport avoids HTTP client's request logging. Telegram places its bot
        # token in the fixed Bot API path, so no URL/exception is surfaced by this adapter.
        try:
            request = httpx.Request(
                method,
                url,
                params=params,
                json=body,
                headers={"Accept": "application/json", "Accept-Encoding": "identity", **headers},
                extensions={"timeout": dict.fromkeys(("connect", "read", "write", "pool"), 4.0)},
            )
            transport = self.transport or httpx.AsyncHTTPTransport(trust_env=False, retries=0)
            async with transport:
                response = await transport.handle_async_request(request)
                provider_status("tool.provider", response.status_code)
                try:
                    rate_limited = response.status_code == 403 and (
                        "retry-after" in response.headers
                        or response.headers.get("x-ratelimit-remaining") == "0"
                    )
                    if (
                        rate_limited
                        or response.status_code in {408, 429}
                        or response.status_code >= 500
                    ):
                        raise NodeFault(
                            "HTTP_UNAVAILABLE",
                            retryable=method == "GET",
                            retry_after_seconds=retry_after_seconds(
                                response.headers.get("Retry-After", ""), datetime.now(UTC)
                            ),
                        )
                    if response.status_code in {401, 403}:
                        raise NodeFault("UNAUTHORIZED")
                    if not 200 <= response.status_code < 300:
                        raise NodeFault("HTTP_REJECTED")
                    encoding = response.headers.get("content-encoding", "identity").lower()
                    mime = response.headers.get("content-type", "").split(";", 1)[0].lower()
                    if encoding != "identity" or mime != "application/json":
                        raise NodeFault("HTTP_INVALID_RESPONSE")
                    content = bytearray()
                    async for chunk in response.aiter_raw():
                        if len(content) + len(chunk) > MAX_RESPONSE:
                            raise NodeFault("HTTP_INVALID_RESPONSE")
                        content.extend(chunk)
                    return decode_json(content), 'rel="next"' in response.headers.get("link", "")
                finally:
                    await response.aclose()
        except (httpx.TimeoutException, TimeoutError):
            raise NodeFault("TIMEOUT", retryable=method == "GET") from None
        except (OSError, httpx.TransportError):
            raise NodeFault("HTTP_UNAVAILABLE", retryable=method == "GET") from None
        except (ValueError, RecursionError, ValidationError):
            raise NodeFault("HTTP_INVALID_RESPONSE") from None

    async def github_files(self, url: str, headers: dict[str, str]) -> JsonObject:
        files: list[JsonValue] = []
        size = 0
        for page in range(1, MAX_PAGES + 1):
            value, more = await self.request(
                "GET",
                url,
                headers=headers,
                params={"page": str(page), "per_page": str(PAGE_SIZE)},
            )
            if not isinstance(value, list) or len(value) > PAGE_SIZE:
                raise NodeFault("HTTP_INVALID_RESPONSE")
            for item in value:
                row = obj(item)
                entry: JsonObject = {
                    "filename": string(row.get("filename"), 1024),
                    "status": string(row.get("status"), 32),
                    "patch": string(row.get("patch", ""), MAX_RESPONSE),
                }
                size += len(json.dumps(entry, ensure_ascii=True))
                if size > DIFF_BUDGET:
                    return {"files": files, "truncated": True}
                files.append(entry)
            if not more:
                return {"files": files, "truncated": False}
        return {"files": files, "truncated": True}

    async def execute(self, tool: str, args: Contract, secret: ActionCredential) -> JsonObject:
        spec = SPECS[tool]
        token = secret.access_token.get_secret_value()
        headers = {"Authorization": "Bearer " + token}
        origin = "https://" + spec.host
        if spec.provider == "github":
            pull = cast(Pull, args)
            headers["X-GitHub-Api-Version"] = "2022-11-28"
            repo = f"{origin}/repos/{secret.resource}"
            if tool == "github.pull_requests.read":
                return await self.github_files(f"{repo}/pulls/{pull.number}/files", headers)
            metadata, _ = await self.request("GET", f"{repo}/pulls/{pull.number}", headers=headers)
            number = obj(metadata).get("number")
            if type(number) is not int or number != pull.number:
                raise NodeFault("HTTP_INVALID_RESPONSE")
            value, _ = await self.request(
                "POST",
                f"{repo}/issues/{pull.number}/comments",
                headers=headers,
                body={"body": cast(Comment, args).body},
            )
            return {"id": identifier(obj(value).get("id"))}
        if spec.provider == "gmail":
            return await self.gmail(tool, args, origin, secret.resource, headers)
        if spec.provider == "sheets":
            spreadsheet, selection = secret.resource.split("/", 1)
            url = f"{origin}/v4/spreadsheets/{spreadsheet}/values/{quote(selection, safe='')}"
            if spec.write:
                value, _ = await self.request(
                    "POST",
                    url + ":append",
                    headers=headers,
                    params={"valueInputOption": "RAW", "insertDataOption": "INSERT_ROWS"},
                    body={"values": cast(JsonValue, cast(Values, args).rows)},
                )
                updated = obj(obj(value).get("updates")).get("updatedRows")
                if type(updated) is not int or updated != len(cast(Values, args).rows):
                    raise NodeFault("HTTP_INVALID_RESPONSE")
                return {"updated_rows": updated}
            value, _ = await self.request(
                "GET",
                url,
                headers=headers,
                params={"valueRenderOption": "FORMATTED_VALUE"},
            )
            values = obj(value).get("values", [])
            if (
                not isinstance(values, list)
                or len(values) > 100
                or any(
                    not isinstance(row, list)
                    or len(row) > 100
                    or any(type(cell) not in {str, int, float, bool} for cell in row)
                    for row in values
                )
                or len(json.dumps(values, ensure_ascii=True)) > DIFF_BUDGET
            ):
                raise NodeFault("HTTP_INVALID_RESPONSE")
            return {"rows": values}
        message = cast(Message, args).text
        if spec.provider == "telegram":
            value, _ = await self.request(
                "POST",
                f"{origin}/bot{token}/sendMessage",
                headers={},
                body={
                    "chat_id": int(secret.resource),
                    "text": message,
                    "link_preview_options": {"is_disabled": True},
                },
            )
            result = obj(success(value).get("result"))
            if obj(result.get("chat")).get("id") != int(secret.resource):
                raise NodeFault("HTTP_INVALID_RESPONSE")
            return {"id": identifier(result.get("message_id"))}
        value, _ = await self.request(
            "POST",
            f"{origin}/api/chat.postMessage",
            headers=headers,
            body={
                "channel": secret.resource,
                "text": message,
                "mrkdwn": False,
                "unfurl_links": False,
                "unfurl_media": False,
            },
        )
        result = success(value)
        if result.get("channel") != secret.resource:
            raise NodeFault("HTTP_INVALID_RESPONSE")
        return {"id": identifier(result.get("ts"))}

    async def gmail(
        self, tool: str, args: Contract, origin: str, mailbox: str, headers: dict[str, str]
    ) -> JsonObject:
        root = f"{origin}/gmail/v1/users/{quote(mailbox, safe='')}"
        if tool == "gmail.read_message":
            mail = cast(Mail, args)
            value, _ = await self.request(
                "GET",
                f"{root}/messages/{mail.id}",
                headers=headers,
                params={"format": "raw"},
            )
            row = obj(value)
            if row.get("id") != mail.id:
                raise NodeFault("HTTP_INVALID_RESPONSE")
            raw = string(row.get("raw"), MAX_RESPONSE)
            try:
                content = base64.b64decode(
                    raw + "=" * (-len(raw) % 4), altchars=b"-_", validate=True
                )
                parsed = BytesParser(policy=policy.default).parsebytes(content)
                plain = parsed.get_body(preferencelist=("plain",))
                body = plain.get_content() if plain else ""
                if not isinstance(body, str):
                    raise ValueError
                return {
                    "id": mail.id,
                    "thread_id": identifier(row.get("threadId")),
                    "subject": str(parsed.get("subject", ""))[:256],
                    "text": body[:12000],
                    "truncated": len(body) > 12000,
                }
            except (ValueError, LookupError, binascii.Error, RecursionError):
                raise NodeFault("HTTP_INVALID_RESPONSE") from None
        draft = cast(Draft, args)
        content_message = EmailMessage()
        content_message["To"] = draft.to
        content_message["Subject"] = draft.subject
        content_message.set_content(draft.body)
        value, _ = await self.request(
            "POST",
            f"{root}/drafts",
            headers=headers,
            body={
                "message": {"raw": base64.urlsafe_b64encode(content_message.as_bytes()).decode()}
            },
        )
        return {"id": identifier(obj(value).get("id"))}


def success(value: JsonValue) -> JsonObject:
    result = obj(value)
    if result.get("ok") is not True:
        if result.get("error") in ("invalid_auth", "not_authed", "token_revoked"):
            raise NodeFault("UNAUTHORIZED")
        raise NodeFault("HTTP_REJECTED")
    return result
