import hmac
import re
from datetime import datetime
from hashlib import sha256
from uuid import UUID

EVENT_ID = re.compile(r"[A-Za-z0-9_.:-]{1,128}", re.ASCII)
SIGNATURE = re.compile(r"v1=[a-f0-9]{64}", re.ASCII)
TIMESTAMP = re.compile(r"[0-9]{1,12}", re.ASCII)
MAX_CLOCK_SKEW = 300
MAX_WEBHOOK_BYTES = 60 * 1024


def verify(
    key: str,
    organization_id: UUID,
    trigger_id: UUID,
    timestamp: str,
    event_id: str,
    signature: str,
    raw: bytes,
    at: datetime,
) -> bool:
    if (
        TIMESTAMP.fullmatch(timestamp) is None
        or EVENT_ID.fullmatch(event_id) is None
        or SIGNATURE.fullmatch(signature) is None
        or abs(at.timestamp() - int(timestamp)) > MAX_CLOCK_SKEW
    ):
        return False
    prefix = f"agentforge.webhook.v1\n{organization_id}\n{trigger_id}\n{timestamp}\n{event_id}\n"
    expected = hmac.new(key.encode("ascii"), prefix.encode("ascii") + raw, sha256).hexdigest()
    return hmac.compare_digest(signature[3:], expected)
