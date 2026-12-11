import hashlib
import json

import pytest
from fastapi.testclient import TestClient

from gateway.main import create_app
from ledger.db import get_database_url
from tests.integration.test_console_backend import _console_client
from tests.integration.test_gateway_roundtrip import FakeProvider, _sqlite_engine


def test_hosted_storage_requires_postgres(monkeypatch):
    monkeypatch.setenv("VERCEL_ENV", "production")
    monkeypatch.delenv("CONTROLPLANE_DATABASE_URL", raising=False)
    monkeypatch.setenv("DATABASE_URL", "sqlite+aiosqlite:///:memory:")
    with pytest.raises(RuntimeError, match="PostgreSQL"):
        get_database_url()


def test_authenticated_roundtrip_and_receipt(tmp_path, monkeypatch):
    tenant = "demo-customer_support"
    credentials = {"play": (tenant, "playground"), "reader": (tenant, "reader"),
                   "second": ("internal_copilot", "reader")}
    registry = {hashlib.sha256(key.encode()).hexdigest(): {"tenant": t, "role": role}
                for key, (t, role) in credentials.items()}
    monkeypatch.setenv("CONTROLPLANE_CREDENTIALS_JSON", json.dumps(registry))
    path = tmp_path / "ledger.db"
    usage = {"prompt_tokens": 3, "completion_tokens": 4, "total_tokens": 7}
    provider = FakeProvider(response={"choices": [{"message": {"content": "Hello!"}}], "usage": usage})
    app = create_app(provider=provider, engine=_sqlite_engine(path), run_migrations=True)
    play = {"Authorization": "Bearer play"}
    with TestClient(app) as gateway:
        result = gateway.post("/v1/chat/completions", headers=play,
                              json={"messages": [{"role": "user", "content": "Hello"}]})
        assert result.status_code == 200
        receipt = result.json()["controlplane"]["request_id"]
        assert result.json()["usage"] == usage
        metadata = result.json()["controlplane"]
        assert metadata["injection_scan"] == "skipped"
        assert metadata["provider_calls"] == 1
        assert metadata["handler_ms"] >= metadata["audit_ms"] >= 0
        assert metadata["handler_ms"] >= metadata["provider_ms"] >= 0
    with _console_client(path) as console:
        access = f"/api/console/access?tenant={tenant}"
        for token, allowed in [("play", False), ("reader", True), ("second", False)]:
            assert console.get(access, headers={"Authorization": f"Bearer {token}"}).json() == {"can_inspect": allowed}
        assert console.get("/api/events").status_code == 401
        assert console.get("/api/events", headers=play).status_code == 403
        assert console.get("/api/events", headers={"Authorization": "Bearer second"}).json() == []
        detail = console.get(f"/api/events/{receipt}", headers={"Authorization": "Bearer reader"}).json()
        assert detail["request"]["tenant_id"] == tenant
        assert detail["request"]["action"]["usage"] == usage
        assert console.get(f"/api/events/{receipt}/verification", headers=play).json() == {
            "request_id": receipt, "persisted": True, "chain": "verified", "decision": "ALLOW", "tenant_id": tenant}
