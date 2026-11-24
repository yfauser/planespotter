"""Tests for the frontend's connectivity probes and verdicts."""
import asyncio
from unittest.mock import AsyncMock, patch

import pytest

from app.services.connectivity import address, frontend_probes, probe, summarise, verdict


class TestAddress:
    """Tests for address."""

    @pytest.mark.parametrize("url, expected", [
        ("https://pais.example/api/v1/compatibility/openai/v1", ("pais.example", 443, "HTTPS")),
        ("http://llm:8080/v1", ("llm", 8080, "HTTP")),
        ("http://api-server:8000", ("api-server", 8000, "HTTP")),
    ])
    def test_host_port_and_protocol(self, url, expected):
        """Test a URL gives its host, its port or the scheme's default, and its protocol."""
        assert address(url) == expected


class TestProbe:
    """Tests for probe."""

    @pytest.mark.asyncio
    async def test_an_open_port_connects(self):
        """Test a listening port reports connected."""
        server = await asyncio.start_server(lambda r, w: w.close(), "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        async with server:
            result = await probe("t", "Test", "127.0.0.1", port, "TCP", "allow")

        assert result["status"] == "connected"
        assert result["error"] is None
        assert result["source"] == "Frontend"
        assert result["policy"] == "allow"

    @pytest.mark.asyncio
    async def test_a_closed_port_is_blocked(self):
        """Test a refused connection reports blocked, with the reason."""
        server = await asyncio.start_server(lambda r, w: w.close(), "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        server.close()
        await server.wait_closed()

        result = await probe("t", "Test", "127.0.0.1", port, "TCP", "deny")

        assert result["status"] == "blocked"
        assert result["error"]


class TestFrontendProbes:
    """Tests for frontend_probes."""

    @pytest.mark.asyncio
    async def test_unconfigured_targets_are_left_out(self):
        """Test only the API server is probed when nothing else is configured."""
        fake = AsyncMock(side_effect=lambda id, *args: {"id": id})
        with patch("app.services.connectivity.probe", fake), \
             patch("app.services.connectivity.settings") as settings:
            settings.api_server_url = "http://api-server:8000"
            settings.database_host = settings.redis_host = settings.llm_base_url = None
            rows = await frontend_probes()

        assert [row["id"] for row in rows] == ["frontend-to-api"]

    @pytest.mark.asyncio
    async def test_configured_targets_are_probed_as_denied(self):
        """Test the database, cache and model are probed with a deny policy."""
        fake = AsyncMock(side_effect=lambda id, dest, host, port, protocol, policy: {
            "id": id, "host": host, "port": port, "policy": policy})
        with patch("app.services.connectivity.probe", fake), \
             patch("app.services.connectivity.settings") as settings:
            settings.api_server_url = "http://api-server:8000"
            settings.database_host, settings.database_port = "10.0.70.20", 5432
            settings.redis_host, settings.redis_port = "valkey", 6379
            settings.llm_base_url = "https://10.0.70.30/api/v1/compatibility/openai/v1"
            rows = await frontend_probes()

        assert rows[0] == {"id": "frontend-to-api", "host": "api-server", "port": 8000, "policy": "allow"}
        assert rows[1:] == [
            {"id": "frontend-to-db", "host": "10.0.70.20", "port": 5432, "policy": "deny"},
            {"id": "frontend-to-valkey", "host": "valkey", "port": 6379, "policy": "deny"},
            {"id": "frontend-to-model", "host": "10.0.70.30", "port": 443, "policy": "deny"},
        ]


class TestVerdicts:
    """Tests for verdict and summarise."""

    @pytest.mark.parametrize("policy, status, expected", [
        ("allow", "connected", "as intended"),
        ("allow", "blocked", "broken"),
        ("deny", "blocked", "as intended"),
        ("deny", "connected", "not enforced"),
    ])
    def test_verdict(self, policy, status, expected):
        """Test a flow is judged by whether it behaves as its policy says."""
        assert verdict({"policy": policy, "status": status}) == expected

    def test_a_row_without_a_policy_is_allowed(self):
        """Test rows from an ADSB-Sync that predates policies are treated as allowed flows."""
        assert verdict({"status": "blocked"}) == "broken"

    @pytest.mark.parametrize("rows, status", [
        ([("allow", "connected"), ("deny", "blocked")], "healthy"),
        ([("allow", "connected"), ("deny", "connected")], "degraded"),
        ([("allow", "blocked"), ("deny", "connected")], "unhealthy"),
    ])
    def test_summary_status(self, rows, status):
        """Test a broken flow outranks an unenforced one in the overall status."""
        summary = summarise([{"policy": p, "status": s} for p, s in rows])
        assert summary["status"] == status
        assert summary["total"] == len(rows)
