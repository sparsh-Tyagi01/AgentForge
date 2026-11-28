"""Deterministic redaction and framing for data sent across trust boundaries."""

import logging
import re
import unicodedata

from pydantic import JsonValue

from app.modules.persistence.validation import CredentialMaterialError, validate_credential_free

EMAIL = re.compile(
    r"(?<![\w.+-])[\w.+-]{1,64}@[a-z0-9.-]{1,253}\.[a-z]{2,24}(?![\w-]|\.[\w-])", re.I
)
SSN = re.compile(r"(?<![\w-])[0-9]{3}-[0-9]{2}-[0-9]{4}(?![\w-])")
PHONE = re.compile(
    r"(?<![\w-])(?:\+[0-9]{1,3}[ -]?)?(?:\([0-9]{3}\)[ -]?|[0-9]{3}[ .-])"
    r"[0-9]{3}[ .-][0-9]{4}(?![\w-])"
)
CARD = re.compile(r"(?<![\w-])(?:[0-9][ -]?){12,18}[0-9](?![\w-])")
FRAMING = re.compile(
    r"<\|[a-z_][a-z_0-9]{0,32}\|>|\[/?INST\]|"
    r"<\s*/?\s*(?:system|assistant|developer|tool|user)\s*>",
    re.I,
)
log = logging.getLogger("agentforge")


def luhn(value: str) -> bool:
    digits = [int(char) for char in value if char.isdecimal()]
    total = 0
    for index, digit in enumerate(reversed(digits)):
        if index % 2:
            digit *= 2
        total += digit - 9 if digit > 9 else digit
    return len(set(digits)) > 1 and total % 10 == 0


def canonical_text(value: str) -> str:
    # Normalize before scanning to prevent compatibility characters and invisible
    # separators from concealing known formats. Preserve ordinary Unicode text.
    return "".join(
        char
        for char in unicodedata.normalize("NFC", value)
        if unicodedata.category(char) not in {"Cf", "Cc"} or char in "\r\n\t"
    )


def mask_text(value: str) -> str:
    clean = canonical_text(value)
    # Use compatibility normalization for detection only when it changes the
    # protected pattern; keep unrelated multilingual text in its original form.
    compatible = unicodedata.normalize("NFKC", clean)
    filtered = FRAMING.sub("[redacted:control]", compatible)
    filtered = EMAIL.sub("[redacted:email]", filtered)
    filtered = SSN.sub("[redacted:identifier]", filtered)
    filtered = CARD.sub(
        lambda match: "[redacted:payment]" if luhn(match[0]) else match[0], filtered
    )
    filtered = PHONE.sub("[redacted:phone]", filtered)
    return filtered if filtered != compatible else clean


def reject_credentials(value: str) -> None:
    validate_credential_free(value)
    validate_credential_free(unicodedata.normalize("NFKC", canonical_text(value)))


def model_text(value: str) -> str:
    """Reject recognized credentials, then redact PII and reserved framing tokens."""
    reject_credentials(value)
    masked = mask_text(value)
    if masked != value:
        log.info("guardrail_text_redacted")
    return masked


def model_data(value: JsonValue) -> JsonValue:
    """For untrusted JSON. Redact string values and keys without hiding credentials."""
    validate_credential_free(value)

    def convert(item: JsonValue) -> JsonValue:
        if isinstance(item, str):
            return model_text(item)
        if isinstance(item, list):
            return [convert(child) for child in item]
        if isinstance(item, dict):
            result: dict[str, JsonValue] = {}
            for key, child in item.items():
                safe = model_text(key)
                if safe in result:
                    raise ValueError("Redaction produced ambiguous object keys")
                result[safe] = convert(child)
            return result
        return "[redacted:payment]" if guarded_integer(item) else item

    return convert(value)


def guarded_integer(value: JsonValue) -> bool:
    if type(value) is not int or not 10**12 <= value < 10**19:
        return False
    return luhn(str(value))


def outbound_has_protected_data(value: JsonValue) -> bool:
    """Inspect typed write arguments. Never alter an exact approved payload."""
    pending = [value]
    try:
        validate_credential_free(value)
        while pending:
            item = pending.pop()
            if isinstance(item, str):
                if model_text(item) != canonical_text(item):
                    return True
            elif isinstance(item, dict):
                pending.extend(item.keys())
                pending.extend(item.values())
            elif isinstance(item, list):
                pending.extend(item)
            elif guarded_integer(item):
                return True
    except CredentialMaterialError:
        return True
    return False
