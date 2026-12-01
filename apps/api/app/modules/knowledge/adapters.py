"""Bounded production adapters for versioned S3, ClamAV and the embedding proxy."""

import base64
import math
import socket
import struct
from hashlib import sha256
from time import monotonic
from typing import NamedTuple, Protocol
from uuid import UUID

import boto3
import httpx
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from pydantic import Field, StrictFloat, ValidationError

from app.core.config import Settings
from app.core.contracts import Contract
from app.core.observability.instrumentation import model_usage, provider_status, sync_dependency
from app.modules.knowledge.contracts import MAX_BYTES, VECTOR_SIZE
from app.security.egress import decode_json
from app.security.guardrails import model_text


class DependencyUnavailable(RuntimeError):
    pass


class Rejected(ValueError):
    pass


class ObjectConflict(ValueError):
    pass


class Store(Protocol):
    def put(self, key: str, content: bytes, checksum: str) -> str: ...
    def read(self, key: str, version: str) -> bytes: ...
    def delete(self, key: str, version: str | None) -> None: ...


class Scanner(Protocol):
    def scan(self, content: bytes) -> None: ...


class Embedder(Protocol):
    def embed(self, organization: UUID, texts: list[str]) -> list[list[float]]: ...


class Dependencies(NamedTuple):
    store: Store
    scanner: Scanner
    embedder: Embedder


class S3Store:
    def __init__(self, settings: Settings) -> None:
        self.bucket = settings.knowledge_bucket
        self.owner = settings.knowledge_bucket_owner
        self.kms = settings.knowledge_kms_key
        self.client = boto3.session.Session().client(
            "s3",
            region_name=settings.knowledge_region,
            config=Config(connect_timeout=2, read_timeout=4, retries={"total_max_attempts": 1}),
        )

    def head(self, key: str) -> tuple[str, str] | None:
        try:
            info = self.client.head_object(
                Bucket=self.bucket, Key=key, ExpectedBucketOwner=self.owner
            )
        except ClientError as error:
            if error.response["Error"].get("Code") in {"404", "NoSuchKey", "NotFound"}:
                return None
            raise DependencyUnavailable("Object metadata unavailable") from None
        except BotoCoreError:
            raise DependencyUnavailable("Object metadata unavailable") from None
        version = self.version(info.get("VersionId"))
        return version, str(info.get("Metadata", {}).get("sha256", ""))

    @staticmethod
    def version(value: object) -> str:
        if not isinstance(value, str) or value == "null" or not 1 <= len(value) <= 1024:
            raise DependencyUnavailable("Versioned bucket required")
        return value

    def put(self, key: str, content: bytes, checksum: str) -> str:
        try:
            versioning = self.client.get_bucket_versioning(
                Bucket=self.bucket,
                ExpectedBucketOwner=self.owner,
            )
            if versioning.get("Status") != "Enabled":
                raise DependencyUnavailable("Versioned bucket required")
            result = self.client.put_object(
                Bucket=self.bucket,
                Key=key,
                Body=content,
                ExpectedBucketOwner=self.owner,
                IfNoneMatch="*",
                ContentType="application/octet-stream",
                ServerSideEncryption="aws:kms",
                SSEKMSKeyId=self.kms,
                Metadata={"sha256": checksum},
                ChecksumSHA256=base64.b64encode(bytes.fromhex(checksum)).decode(),
            )
            return self.version(result.get("VersionId"))
        except ClientError as error:
            if error.response["Error"].get("Code") not in {"412", "PreconditionFailed"}:
                raise DependencyUnavailable("Object upload unavailable") from None
        except BotoCoreError:
            raise DependencyUnavailable("Object upload unavailable") from None
        found = self.head(key)
        if found is None:
            raise DependencyUnavailable("Object upload unavailable")
        if found[1] != checksum:
            raise ObjectConflict("Key already contains a different document")
        return found[0]

    def read(self, key: str, version: str) -> bytes:
        try:
            data = self.client.get_object(
                Bucket=self.bucket, Key=key, VersionId=version, ExpectedBucketOwner=self.owner
            )
            with data["Body"] as body:
                result = body.read(MAX_BYTES + 1)
        except (ClientError, BotoCoreError, OSError):
            raise DependencyUnavailable("Object read unavailable") from None
        if len(result) > MAX_BYTES:
            raise Rejected("DOCUMENT_LIMIT")
        return bytes(result)

    def delete(self, key: str, version: str | None) -> None:
        if version is None:
            existing = self.head(key)
            if existing is None:
                return
            version = existing[0]
        try:
            self.client.delete_object(
                Bucket=self.bucket, Key=key, VersionId=version, ExpectedBucketOwner=self.owner
            )
        except ClientError as error:
            if error.response["Error"].get("Code") not in {"404", "NoSuchKey", "NoSuchVersion"}:
                raise DependencyUnavailable("Object deletion unavailable") from None
        except BotoCoreError:
            raise DependencyUnavailable("Object deletion unavailable") from None


class ClamAV:
    def __init__(self, host: str, port: int) -> None:
        self.address = (host, port)

    def scan(self, content: bytes) -> None:
        end = monotonic() + 8
        try:
            with socket.create_connection(self.address, timeout=2) as stream:
                stream.settimeout(3)
                stream.sendall(b"zINSTREAM\x00")
                for offset in range(0, len(content), 16384):
                    chunk = content[offset : offset + 16384]
                    stream.sendall(struct.pack("!I", len(chunk)) + chunk)
                stream.sendall(b"\x00\x00\x00\x00")
                response = bytearray()
                while len(response) < 512 and b"\x00" not in response and monotonic() < end:
                    chunk = stream.recv(512 - len(response))
                    if not chunk:
                        break
                    response.extend(chunk)
        except OSError:
            raise DependencyUnavailable("Scanner unavailable") from None
        if response == b"stream: OK\x00":
            return
        if response.startswith(b"stream: ") and response.endswith(b" FOUND\x00"):
            raise Rejected("MALWARE_DETECTED")
        raise DependencyUnavailable("Scanner verdict unavailable")


class VectorRow(Contract):
    index: int = Field(ge=0, le=15)
    embedding: list[StrictFloat] = Field(min_length=VECTOR_SIZE, max_length=VECTOR_SIZE)
    object: str = "embedding"


class EmbeddingResponse(Contract):
    data: list[VectorRow] = Field(min_length=1, max_length=16)
    model: str
    object: str = "list"
    usage: dict[str, int] | None = None


def vector_literal(vector: list[float]) -> str:
    if (
        len(vector) != VECTOR_SIZE
        or any(not math.isfinite(item) or abs(item) > 1e6 for item in vector)
        or max(map(abs, vector), default=0) < 1e-20
    ):
        raise ValueError("Invalid embedding")
    return "[" + ",".join(format(item, ".9g") for item in vector) + "]"


class LiteLLMEmbedder:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    @sync_dependency("model.embedding")
    def embed(self, organization: UUID, texts: list[str]) -> list[list[float]]:
        settings = self.settings
        key = settings.knowledge_keys.get(organization)
        if key is None or not 1 <= len(texts) <= 16 or any(not 1 <= len(s) <= 2000 for s in texts):
            raise DependencyUnavailable("Embedding configuration unavailable")
        try:
            protected_inputs = [model_text(value) for value in texts]
            if any(not value or len(value) > 2000 for value in protected_inputs):
                raise ValueError("Invalid protected embedding input")
            with httpx.Client(trust_env=False, timeout=httpx.Timeout(5, connect=2)) as client:
                with client.stream(
                    "POST",
                    settings.litellm_origin + "/v1/embeddings",
                    headers={
                        "Authorization": "Bearer " + key.get_secret_value(),
                        "Accept-Encoding": "identity",
                        "x-litellm-num-retries": "0",
                    },
                    json={
                        "model": settings.knowledge_embedding_model,
                        "input": protected_inputs,
                        "dimensions": VECTOR_SIZE,
                        "encoding_format": "float",
                        "num_retries": 0,
                        "disable_fallbacks": True,
                    },
                ) as response:
                    provider_status("model.embedding", response.status_code)
                    if (
                        response.status_code != 200
                        or response.headers.get("content-encoding", "identity") != "identity"
                        or response.headers.get("content-type", "").split(";", 1)[0]
                        != "application/json"
                    ):
                        raise DependencyUnavailable("Embedding provider unavailable")
                    data = bytearray()
                    until = monotonic() + 8
                    for chunk in response.iter_raw():
                        if len(data) + len(chunk) > 524288 or monotonic() >= until:
                            raise DependencyUnavailable("Embedding response limit exceeded")
                        data.extend(chunk)
            envelope = EmbeddingResponse.model_validate(decode_json(data))
            ordered = sorted(envelope.data, key=lambda row: row.index)
            if [row.index for row in ordered] != list(
                range(len(texts))
            ) or envelope.model != settings.knowledge_embedding_response_model:
                raise ValueError("Unbound embedding response")
            for row in ordered:
                vector_literal(row.embedding)
            tokens = (envelope.usage or {}).get("prompt_tokens", 0)
            model_usage(
                settings.knowledge_embedding_response_model,
                input_tokens=tokens if 0 <= tokens <= 10_000_000 else 0,
                output_tokens=0,
                embedding=True,
            )
            return [row.embedding for row in ordered]
        except (httpx.HTTPError, ValidationError, ValueError, RecursionError):
            raise DependencyUnavailable("Invalid embedding response") from None


def object_key(organization: UUID, document: UUID) -> str:
    return f"knowledge/{organization}/{document}/original"


def production(settings: Settings) -> Dependencies:
    return Dependencies(
        S3Store(settings),
        ClamAV(settings.knowledge_scanner_host, settings.knowledge_scanner_port),
        LiteLLMEmbedder(settings),
    )


def checksum(content: bytes) -> str:
    return sha256(content).hexdigest()
