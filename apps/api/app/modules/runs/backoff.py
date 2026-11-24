from datetime import timedelta
from hashlib import sha256
from uuid import UUID


def retry_delay(key: UUID, attempt: int, *, base: float, cap: float) -> timedelta:
    """Bound exponential backoff with stable, independently seeded jitter."""
    window = min(cap / 1.25, base * 2 ** min(attempt - 1, 16))
    seed = sha256(key.bytes + attempt.to_bytes(4)).digest()
    jitter = int.from_bytes(seed[:4]) / (1 << 32)
    return timedelta(seconds=window * (1 + jitter / 4))
