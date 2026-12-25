from fastapi.testclient import TestClient

from app.main import app


client = TestClient(app)


def test_well_known_and_mcp_discovery():
    for path in (
        "/health",
        "/.well-known/x402.json",
        "/.well-known/x402-payto.json",
        "/.well-known/x402-receipt.json",
        "/.well-known/agent.json",
        "/.well-known/mcp/server-card.json",
        "/mcp",
        "/llms.txt",
    ):
        res = client.get(path)
        assert res.status_code == 200, f"{path} returned {res.status_code}"

    payto = client.get("/.well-known/x402-payto.json").json()
    assert payto["version"] == "x402payto1"
    assert payto["payTo"] == "0xEbA2821B8E37eb5a231c074345c991Cb1F139920"
    assert len(payto["entries"]) == 4


def test_openapi_bazaar_x_payment_info():
    spec = client.get("/openapi.json").json()
    expected = {
        "/api/v1/bazaar/assess-asset": "0.005",
        "/api/v1/bazaar/assess-route": "0.015",
        "/api/v1/bazaar/catbond-triggers": "0.010",
    }
    for path, amount in expected.items():
        info = spec["paths"][path]["post"]["x-payment-info"]
        assert info["authMode"] == "payment-required"
        assert info["price"]["amount"] == amount
        assert len(info["protocols"]) == 4


def test_mcp_jsonrpc_and_admin_lock(monkeypatch):
    init = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "initialize"})
    assert init.status_code == 200
    assert init.json()["result"]["serverInfo"]["name"] == "global-earthquake-agent"

    listed = client.post("/mcp", json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    names = {t["name"] for t in listed.json()["result"]["tools"]}
    assert {"assess_seismic_asset", "assess_seismic_route", "get_catbond_triggers", "list_seismic_presets"} <= names

    presets = client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "list_seismic_presets", "arguments": {}}},
    )
    assert presets.status_code == 200
    assert presets.json()["result"]["isError"] is False

    monkeypatch.setenv("ADMIN_API_KEY", "prod-secret-key")
    blocked = client.post("/api/security-gate/trip-circuit-breaker")
    assert blocked.status_code == 401
