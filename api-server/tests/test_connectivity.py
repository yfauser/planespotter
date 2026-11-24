"""Tests for the connectivity matrix behind the micro-segmentation demo."""
from unittest.mock import MagicMock, patch

import pytest

from app.routers.health import summarise

OPEN = {"connected": True, "latency_ms": 1.0, "error": None}
SHUT = {"connected": False, "latency_ms": 2000.0, "error": "Connection timed out"}


def _settings(llm_base_url=None):
    settings = MagicMock()
    settings.database_host, settings.database_port = "10.0.70.20", 5432
    settings.redis_host, settings.redis_port = "valkey", 6379
    settings.adsb_sync_host, settings.adsb_sync_port = "adsb-sync", 9090
    settings.llm_base_url = llm_base_url
    return settings


class TestConnectivityMatrix:
    """Tests for GET /api/v1/connectivity."""

    def test_the_api_servers_flows_carry_their_policy(self, client):
        """Test the API server probes the database, cache and model as allowed, and OpenSky as denied."""
        probed = []

        def check(host, port, timeout=2.0):
            probed.append((host, port))
            return SHUT if host == "opensky-network.org" else OPEN

        with patch("app.routers.health.settings", _settings("https://10.0.70.30/api/v1/compatibility/openai/v1")), \
             patch("app.routers.health.check_tcp_connection", side_effect=check), \
             patch("app.routers.health.httpx.AsyncClient", side_effect=OSError("unreachable")):
            data = client.get("/api/v1/connectivity").json()

        own = {c["id"]: c for c in data["connections"] if c["source"] == "API Server"}
        assert {id: (c["policy"], c["status"]) for id, c in own.items()} == {
            "api-to-db": ("allow", "connected"),
            "api-to-valkey": ("allow", "connected"),
            "api-to-model": ("allow", "connected"),
            "api-to-opensky": ("deny", "blocked"),
        }
        assert own["api-to-model"]["port"] == 443
        assert ("10.0.70.30", 443) in probed

    def test_no_model_row_without_a_model(self, client):
        """Test the model is not probed when LLM_BASE_URL is unset."""
        with patch("app.routers.health.settings", _settings()), \
             patch("app.routers.health.check_tcp_connection", return_value=OPEN), \
             patch("app.routers.health.httpx.AsyncClient", side_effect=OSError("unreachable")):
            data = client.get("/api/v1/connectivity").json()

        assert "api-to-model" not in {c["id"] for c in data["connections"]}

    def test_an_unreachable_adsb_sync_breaks_its_allowed_flows(self, client):
        """Test ADSB-Sync's flows are reported as allowed and blocked when it cannot be reached."""
        with patch("app.routers.health.settings", _settings()), \
             patch("app.routers.health.check_tcp_connection", return_value=OPEN), \
             patch("app.routers.health.httpx.AsyncClient", side_effect=OSError("unreachable")):
            data = client.get("/api/v1/connectivity").json()

        adsb = [c for c in data["connections"] if c["source"] == "ADSB-Sync"]
        assert {(c["policy"], c["status"]) for c in adsb} == {("allow", "blocked")}
        assert data["summary"]["status"] == "unhealthy"


class TestSummarise:
    """Tests for summarise."""

    @pytest.mark.parametrize("rows, status, broken, not_enforced", [
        ([("allow", "connected"), ("deny", "blocked")], "healthy", 0, 0),
        ([("allow", "connected"), ("deny", "connected")], "degraded", 0, 1),
        ([("allow", "blocked"), ("deny", "connected")], "unhealthy", 1, 1),
    ])
    def test_counts_and_status(self, rows, status, broken, not_enforced):
        """Test a blocked allowed flow is broken, an open denied flow is not enforced, and broken wins."""
        summary = summarise([{"policy": p, "status": s} for p, s in rows])

        assert (summary["status"], summary["broken"], summary["not_enforced"]) == (status, broken, not_enforced)
        assert summary["as_intended"] == len(rows) - broken - not_enforced

    def test_a_row_without_a_policy_is_allowed(self):
        """Test a row from an ADSB-Sync that predates policies counts as an allowed flow."""
        assert summarise([{"status": "blocked"}])["broken"] == 1
