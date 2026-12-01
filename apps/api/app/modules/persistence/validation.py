"""Credential-shaped values are not workflow configuration; use connection references."""

import re
import unicodedata

from pydantic import JsonValue

SENSITIVE_KEYS = frozenset(
    {
        "access_token",
        "refresh_token",
        "id_token",
        "client_secret",
        "api_key",
        "password",
        "private_key",
        "authorization",
        "secret_access_key",
        "session_token",
        "client_assertion",
        "set_cookie",
        "cookie",
    }
)
CREDENTIAL_PATTERN = re.compile(
    r"Bearer\s+[A-Za-z0-9_./+=:-]{8,}|eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"
    r"|gh[pousr]_[A-Za-z0-9]{16,}|github_pat_[A-Za-z0-9_]{16,}|xox[bpars]-[A-Za-z0-9-]{16,}"
    r"|sk-(?:proj-)?[A-Za-z0-9_-]{16,}|-----BEGIN [A-Z ]*PRIVATE KEY-----"
    r"|\b(?:AQ\.|AIza)[A-Za-z0-9_-]{20,}|\baf_(?:sa|wk|inv)_[A-Za-z0-9_-]{20,}"
    r"|\b(?:rk|sk)_(?:test|live)_[A-Za-z0-9]{12,}"
    r"|\b(?:AKIA|ASIA)[A-Z0-9]{16}\b|\b[0-9]{6,20}:[a-z0-9_-]{30,128}\b",
    re.IGNORECASE,
)

SENSITIVE_KEY_FORMS = frozenset(key.replace("_", "") for key in SENSITIVE_KEYS)


class CredentialMaterialError(ValueError):
    pass


def validate_credential_free(value: JsonValue) -> None:
    pending = [(value, 0)]
    visited = 0
    while pending:
        item, depth = pending.pop()
        visited += 1
        if depth > 64 or visited > 10000:
            raise CredentialMaterialError("Configuration exceeds structural limits")
        if isinstance(item, dict):
            for key, child in item.items():
                normalized = "".join(
                    char
                    for char in unicodedata.normalize("NFKC", key)
                    if unicodedata.category(char) != "Cf"
                )
                compact = re.sub(r"[\s_-]+", "", normalized.casefold())
                if compact in SENSITIVE_KEY_FORMS or CREDENTIAL_PATTERN.search(normalized):
                    raise CredentialMaterialError(
                        "Credential fields are not allowed in configuration"
                    )
                pending.append((child, depth + 1))
        elif isinstance(item, list):
            pending.extend((child, depth + 1) for child in item)
        elif isinstance(item, str) and CREDENTIAL_PATTERN.search(item):
            raise CredentialMaterialError(
                "Credential-shaped literals are not allowed in configuration"
            )
