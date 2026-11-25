"""Workflow-facing provider action contracts and deployment-owned credential envelopes."""

from dataclasses import dataclass
from re import fullmatch
from typing import Annotated, Literal, get_args
from uuid import UUID

from pydantic import AwareDatetime, ConfigDict, Field, StringConstraints, model_validator

from app.core.contracts import Contract
from app.modules.integrations.provider import Token

Provider = Literal["github", "telegram", "gmail", "slack", "sheets"]
Action = Literal[
    "github.pull_requests.read",
    "github.pull_requests.comment",
    "telegram.send_message",
    "gmail.read_message",
    "gmail.create_draft",
    "slack.post_message",
    "sheets.read_values",
    "sheets.append_values",
]
ACTIONS = frozenset(get_args(Action))
Id = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{1,128}$")]
Text = Annotated[str, StringConstraints(min_length=1, max_length=3500)]
Repo = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9-]{0,38}/[a-z0-9_.-]{1,100}$")]
PullNumber = Annotated[int, Field(ge=1, le=2147483647)]
Email = Annotated[
    str,
    StringConstraints(max_length=254, pattern=r"^[A-Za-z0-9_+.-]+@[a-z0-9-]+(?:\.[a-z0-9-]+)+$"),
]
Cell = Annotated[str, StringConstraints(max_length=512)] | int | bool | float
Rows = Annotated[
    list[Annotated[list[Cell], Field(min_length=1, max_length=20)]],
    Field(min_length=1, max_length=20),
]
GMAIL = "https://www.googleapis.com/auth/gmail."
SHEETS = "https://www.googleapis.com/auth/spreadsheets"


class Pull(Contract):
    repository: Repo
    number: PullNumber


class Comment(Pull):
    body: Text


class Message(Contract):
    text: Text


class Mail(Contract):
    id: Id


class Draft(Contract):
    to: Email
    subject: Annotated[str, StringConstraints(pattern=r"^[^\r\n\x00-\x1f\x7f]{1,160}$")]
    body: Text


class Values(Contract):
    rows: Rows


class ReadRange(Contract):
    pass


@dataclass(frozen=True)
class ActionSpec:
    provider: Provider
    host: str
    scope: str
    arguments: type[Contract]
    write: bool = False


SPECS: dict[str, ActionSpec] = {
    "github.pull_requests.read": ActionSpec("github", "api.github.com", "pull_requests:read", Pull),
    "github.pull_requests.comment": ActionSpec(
        "github", "api.github.com", "pull_requests:write", Comment, True
    ),
    "telegram.send_message": ActionSpec("telegram", "api.telegram.org", "bot:send", Message, True),
    "gmail.read_message": ActionSpec("gmail", "gmail.googleapis.com", GMAIL + "readonly", Mail),
    "gmail.create_draft": ActionSpec(
        "gmail", "gmail.googleapis.com", GMAIL + "compose", Draft, True
    ),
    "slack.post_message": ActionSpec("slack", "slack.com", "chat:write", Message, True),
    "sheets.read_values": ActionSpec(
        "sheets", "sheets.googleapis.com", SHEETS + ".readonly", ReadRange
    ),
    "sheets.append_values": ActionSpec("sheets", "sheets.googleapis.com", SHEETS, Values, True),
}

RESOURCE_PATTERNS = {
    "github": r"[a-z0-9][a-z0-9-]{0,38}/[a-z0-9_.-]{1,100}",
    "telegram": r"-?[1-9][0-9]{0,18}",
    "gmail": r"[a-z0-9_+.-]+@[a-z0-9-]+(?:\.[a-z0-9-]+)+",
    "slack": r"[CGD][A-Z0-9]{8,31}",
    "sheets": r"[A-Za-z0-9_-]{10,128}/[a-zA-Z0-9_]{1,50}![A-Z]{1,3}[1-9][0-9]{0,5}"
    r":[A-Z]{1,3}[1-9][0-9]{0,5}",
}


class ResourceBinding(Contract):
    provider: Provider
    resource: str = Field(max_length=254)
    scopes: list[str] = Field(min_length=1, max_length=4)
    recipient_domain: str | None = Field(default=None, max_length=253)

    @model_validator(mode="after")
    def validate_binding(self) -> "ResourceBinding":
        scopes = {spec.scope for spec in SPECS.values() if spec.provider == self.provider}
        if self.provider == "github":
            scopes.add("pull_requests:read")
        if (
            not fullmatch(RESOURCE_PATTERNS[self.provider], self.resource)
            or len(set(self.scopes)) != len(self.scopes)
            or not set(self.scopes) <= scopes
            or self.recipient_domain is not None
            and not fullmatch(r"[a-z0-9-]+(?:\.[a-z0-9-]+)+", self.recipient_domain)
            or (self.recipient_domain is not None) != (GMAIL + "compose" in self.scopes)
            or self.provider == "github"
            and self.resource.split("/", 1)[1] in {".", ".."}
        ):
            raise ValueError("Invalid provider resource or scope binding")
        return self


class RegisterBinding(ResourceBinding):
    id: Annotated[UUID, Field(strict=False)]


class BindingOutput(RegisterBinding):
    status: Literal["ACTIVE", "REVOKED"]


class ActionCredential(ResourceBinding):
    model_config = ConfigDict(hide_input_in_errors=True)

    access_token: Token
    expires_at: AwareDatetime

    @model_validator(mode="after")
    def telegram_path_token(self) -> "ActionCredential":
        if self.provider == "telegram" and not fullmatch(
            r"[0-9]{1,20}:[A-Za-z0-9_-]{20,128}", self.access_token.get_secret_value()
        ):
            raise ValueError("Invalid Bot API credential")
        return self
