import asyncio
from uuid import uuid4

import pytest
from app.modules.nodes.contracts import NodeFault
from app.modules.tools.gateway import AuthorizedHttpAction, HttpPermit

TARGET = "https://reports.example.net/read"


def test_outbound_wrapper_rejects_changed_target_tenant_and_second_use():
    class Outbound:
        calls = 0

        async def get_json(self, organization_id, url):
            self.calls += 1
            return {"ok": True}

    org = uuid4()
    outbound = Outbound()
    action = AuthorizedHttpAction(HttpPermit(org, TARGET), outbound)

    async def check():
        for tenant, url in [(uuid4(), TARGET), (org, TARGET + "-changed")]:
            with pytest.raises(NodeFault, match="UNAUTHORIZED"):
                await action.get_json(tenant, url)
        assert outbound.calls == 0
        assert await action.get_json(org, TARGET) == {"ok": True}
        with pytest.raises(NodeFault, match="UNAUTHORIZED"):
            await action.get_json(org, TARGET)
        assert outbound.calls == 1

    asyncio.run(check())
