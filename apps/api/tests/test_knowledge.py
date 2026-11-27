import json
import socket

import pytest
from app.modules.knowledge.adapters import ClamAV, DependencyUnavailable, Rejected, vector_literal
from app.modules.knowledge.service import chunks, parse_text


def test_normalization_chunk_offsets_and_overlap():
    document = ("Cafe\u0301 data " * 700).encode() + b"\r\nEND"
    normalized = parse_text(document)
    indexed = chunks(document)
    assert "Café" in normalized and "\r" not in normalized
    assert len(indexed) > 1
    assert indexed[0].end - indexed[1].start == 150
    assert all(normalized[chunk.start : chunk.end] == chunk.text for chunk in indexed)


@pytest.mark.parametrize(
    "raw", [b"", b"ab\x00cd", b"\xff\xfe", b"x" * 131073, b"Bearer " + b"A" * 30]
)
def test_extraction_rejects_binary_oversize_and_protected_content(raw):
    with pytest.raises(Rejected):
        chunks(raw)


@pytest.mark.parametrize(
    "reply, error",
    [
        (b"stream: OK\x00", None),
        (b"stream: Eicar-Test-Signature FOUND\x00", Rejected),
        (b"stream: OK", DependencyUnavailable),
        (b"stream: read error ERROR\x00", DependencyUnavailable),
    ],
)
def test_scanner_protocol_requires_complete_verdict(monkeypatch, reply, error):
    class Stream:
        sent = []
        replies = iter([reply, b""])

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def settimeout(self, _):
            pass

        def sendall(self, data):
            self.sent.append(data)

        def recv(self, _):
            return next(self.replies)

    stream = Stream()
    monkeypatch.setattr(socket, "create_connection", lambda *_, **__: stream)
    if error:
        with pytest.raises(error):
            ClamAV("clamav.local", 3310).scan(b"hello")
    else:
        ClamAV("clamav.local", 3310).scan(b"hello")
    assert stream.sent == [b"zINSTREAM\x00", b"\x00\x00\x00\x05hello", b"\x00\x00\x00\x00"]


def test_embedding_vectors_reject_nonfinite_and_zero_values():
    assert vector_literal([1.0] * 384).startswith("[1,")
    for vector in ([0.0] * 384, [float("inf")] * 384, [1.0] * 383):
        with pytest.raises(ValueError):
            vector_literal(vector)


def test_s3_conditional_replay_and_exact_version_deletion(monkeypatch):
    import base64
    from types import SimpleNamespace

    import boto3
    from app.modules.knowledge import adapters
    from botocore.stub import Stubber

    client = boto3.session.Session(
        aws_access_key_id="fixture-access",
        aws_secret_access_key="fixture-secret",
    ).client("s3", region_name="us-east-1")
    monkeypatch.setattr(
        adapters.boto3.session, "Session", lambda: SimpleNamespace(client=lambda *_, **__: client)
    )
    bucket, owner, key, kms = "private-fixture", "123456789012", "knowledge/org/doc/original", "kms"
    settings = SimpleNamespace(
        knowledge_bucket=bucket,
        knowledge_bucket_owner=owner,
        knowledge_region="us-east-1",
        knowledge_kms_key=kms,
    )
    content = b"same content"
    checksum = adapters.checksum(content)
    base = {"Bucket": bucket, "Key": key, "ExpectedBucketOwner": owner}
    put = {
        **base,
        "Body": content,
        "IfNoneMatch": "*",
        "ContentType": "application/octet-stream",
        "ServerSideEncryption": "aws:kms",
        "SSEKMSKeyId": kms,
        "Metadata": {"sha256": checksum},
        "ChecksumSHA256": base64.b64encode(bytes.fromhex(checksum)).decode(),
    }
    with Stubber(client) as stub:
        stub.add_response(
            "get_bucket_versioning",
            {"Status": "Enabled"},
            {"Bucket": bucket, "ExpectedBucketOwner": owner},
        )
        stub.add_client_error(
            "put_object",
            service_error_code="PreconditionFailed",
            http_status_code=412,
            expected_params=put,
        )
        stub.add_response(
            "head_object", {"VersionId": "v1", "Metadata": {"sha256": checksum}}, base
        )
        stub.add_response("delete_object", {"VersionId": "v1"}, {**base, "VersionId": "v1"})
        adapter = adapters.S3Store(settings)
        assert adapter.put(key, content, checksum) == "v1"
        adapter.delete(key, "v1")
        stub.assert_no_pending_responses()


def test_embeddings_validate_shape_and_bind_model(monkeypatch):
    from types import SimpleNamespace
    from uuid import uuid4

    import httpx
    from app.modules.knowledge import adapters
    from pydantic import SecretStr

    responses = iter(["configured-model", "wrong-model"])
    constructor = httpx.Client
    organization = uuid4()
    settings = SimpleNamespace(
        litellm_origin="https://proxy.example.net",
        knowledge_embedding_model="embed",
        knowledge_embedding_response_model="configured-model",
        knowledge_keys={organization: SecretStr("test-embedding-key")},
    )

    def outbound(request):
        body = json.loads(request.content)
        assert request.url.path == "/v1/embeddings" and body["dimensions"] == 384
        assert request.headers["authorization"] == "Bearer test-embedding-key"
        payload = {"data": [{"index": 0, "embedding": [0.12] * 384}], "model": next(responses)}
        return httpx.Response(
            200,
            headers={"content-type": "application/json"},
            stream=httpx.ByteStream(json.dumps(payload).encode()),
        )

    monkeypatch.setattr(
        adapters.httpx,
        "Client",
        lambda **opts: constructor(transport=httpx.MockTransport(outbound), **opts),
    )
    adapter = adapters.LiteLLMEmbedder(settings)
    assert len(adapter.embed(organization, ["sample"])[0]) == 384
    with pytest.raises(DependencyUnavailable):
        adapter.embed(organization, ["sample"])
