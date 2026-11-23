import pytest
from app.main import create_app
from fastapi.testclient import TestClient


class Probe:
    def __init__(self, failures: set[str] | None = None) -> None:
        self.failures = failures or set()
        self.closed = False

    def postgres(self) -> None:
        if "postgres" in self.failures:
            raise ConnectionError("postgresql://secret-password@internal-host")

    def redis(self) -> None:
        if "redis" in self.failures:
            raise TimeoutError("redis://secret-password@internal-host")

    def close(self) -> None:
        self.closed = True


@pytest.fixture
def probe():
    return Probe()


@pytest.fixture
def client(probe):
    with TestClient(create_app(probe)) as client:
        yield client
