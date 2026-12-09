"""Tests for frontend page routes."""
import pytest
from unittest.mock import patch, AsyncMock


class TestHealthzEndpoint:
    """Tests for healthz endpoint."""

    def test_healthz_returns_ok(self, client):
        """Test healthz endpoint returns ok status."""
        response = client.get("/healthz")
        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "ok"


class TestIndexPage:
    """Tests for index page."""

    def test_index_returns_html(self, client):
        """Test index page returns HTML."""
        response = client.get("/")
        assert response.status_code == 200
        assert "text/html" in response.headers["content-type"]


class TestSearchPage:
    """Tests for search page."""

    def test_search_page_without_query(self, client, mock_api_client):
        """Test search page renders without search query."""
        with patch("app.routers.pages.api_client", mock_api_client):
            response = client.get("/search")

        assert response.status_code == 200
        assert "text/html" in response.headers["content-type"]
        # API should not be called without search params
        mock_api_client.search_aircraft.assert_not_called()

    def test_search_page_with_manufacturer_filter(
        self, client, mock_api_client, sample_search_results
    ):
        """Test search page with manufacturer filter."""
        mock_api_client.search_aircraft.return_value = sample_search_results

        with patch("app.routers.pages.api_client", mock_api_client):
            response = client.get("/search?manufacturer=Boeing")

        assert response.status_code == 200
        mock_api_client.search_aircraft.assert_called_once()
        call_kwargs = mock_api_client.search_aircraft.call_args[1]
        assert call_kwargs["manufacturer"] == "Boeing"

    def test_search_page_with_status_filter(
        self, client, mock_api_client, sample_search_results
    ):
        """Test search page with airborne status filter."""
        mock_api_client.search_aircraft.return_value = sample_search_results

        with patch("app.routers.pages.api_client", mock_api_client):
            response = client.get("/search?status=airborne")

        assert response.status_code == 200
        mock_api_client.search_aircraft.assert_called_once()
        call_kwargs = mock_api_client.search_aircraft.call_args[1]
        assert call_kwargs["status"] == "airborne"

    def test_search_page_with_pagination(
        self, client, mock_api_client, sample_search_results
    ):
        """Test search page with pagination."""
        mock_api_client.search_aircraft.return_value = sample_search_results

        with patch("app.routers.pages.api_client", mock_api_client):
            response = client.get("/search?manufacturer=Boeing&page=2")

        assert response.status_code == 200
        call_kwargs = mock_api_client.search_aircraft.call_args[1]
        assert call_kwargs["page"] == 2

    def test_search_page_api_error(self, client, mock_api_client):
        """Test search page handles API errors gracefully."""
        mock_api_client.search_aircraft.side_effect = Exception("Connection failed")

        with patch("app.routers.pages.api_client", mock_api_client):
            response = client.get("/search?manufacturer=Boeing")

        assert response.status_code == 200
        # Page should still render with error message


class TestAircraftDetailPage:
    """Tests for aircraft detail page."""

    def test_aircraft_detail_found(
        self, client, mock_api_client, sample_aircraft_data
    ):
        """Test aircraft detail page when aircraft found."""
        mock_api_client.get_aircraft.return_value = sample_aircraft_data

        with patch("app.routers.pages.api_client", mock_api_client):
            response = client.get("/aircraft/abc123")

        assert response.status_code == 200
        assert "text/html" in response.headers["content-type"]
        mock_api_client.get_aircraft.assert_called_once_with("abc123")

    def test_aircraft_detail_not_found(self, client, mock_api_client):
        """Test aircraft detail page when aircraft not found."""
        mock_api_client.get_aircraft.return_value = None

        with patch("app.routers.pages.api_client", mock_api_client):
            response = client.get("/aircraft/nonexistent")

        assert response.status_code == 200
        # Page renders but shows error message

    def test_aircraft_detail_api_error(self, client, mock_api_client):
        """Test aircraft detail page handles API errors."""
        mock_api_client.get_aircraft.side_effect = Exception("Connection failed")

        with patch("app.routers.pages.api_client", mock_api_client):
            response = client.get("/aircraft/abc123")

        assert response.status_code == 200
        # Page should still render with error message


class TestHealthPage:
    """Tests for health dashboard page."""

    def test_health_page_with_data(self, client, mock_api_client, sample_health_data):
        """Test health page renders with health data."""
        mock_api_client.get_health.return_value = sample_health_data

        with patch("app.routers.pages.api_client", mock_api_client):
            response = client.get("/health")

        assert response.status_code == 200
        assert "text/html" in response.headers["content-type"]

    def test_health_page_no_data(self, client, mock_api_client):
        """Test health page renders when API returns None."""
        mock_api_client.get_health.return_value = None

        with patch("app.routers.pages.api_client", mock_api_client):
            response = client.get("/health")

        assert response.status_code == 200

    def test_health_page_uses_default_grafana_url(self, client, mock_api_client, sample_health_data):
        """Test health page renders Grafana iframes with default URL."""
        mock_api_client.get_health.return_value = sample_health_data

        with patch("app.routers.pages.api_client", mock_api_client):
            response = client.get("/health")

        assert response.status_code == 200
        html = response.text
        assert "http://localhost:3000/d/http-traffic" in html
        assert "http://localhost:3000/d/data-stores" in html
        assert "http://localhost:3000/d/container-metrics" in html
        assert "http://localhost:3000/d/planespotter-logs" in html

    def test_health_page_uses_custom_grafana_url(self, mock_api_client, sample_health_data):
        """Test health page renders Grafana iframes with custom URL."""
        mock_api_client.get_health.return_value = sample_health_data

        with patch("app.routers.pages.api_client", mock_api_client), \
             patch("app.routers.pages.settings") as mock_settings:
            mock_settings.grafana_url = "/grafana"
            from fastapi.testclient import TestClient
            from app.main import app
            with TestClient(app) as test_client:
                response = test_client.get("/health")

        assert response.status_code == 200
        html = response.text
        assert "/grafana/d/http-traffic" in html
        assert "/grafana/d/data-stores" in html
        assert "/grafana/d/container-metrics" in html
        assert "/grafana/d/planespotter-logs" in html
        # JS variable should also use custom URL
        assert "var GRAFANA_URL = '/grafana'" in html


def _row(id, source, destination, policy, status):
    return {"id": id, "source": source, "destination": destination, "port": 5432,
            "protocol": "TCP", "policy": policy, "status": status, "latency_ms": 1.0,
            "error": None if status == "connected" else "Connection timed out"}


class TestConnectivityPage:
    """Tests for connectivity page."""

    def test_connectivity_page_with_data(
        self, client, mock_api_client, sample_connectivity_data
    ):
        """Test connectivity page renders with data."""
        mock_api_client.get_connectivity.return_value = sample_connectivity_data

        with patch("app.routers.pages.api_client", mock_api_client), \
             patch("app.routers.pages.frontend_probes", AsyncMock(return_value=[])):
            response = client.get("/connectivity")

        assert response.status_code == 200
        assert "text/html" in response.headers["content-type"]
        assert "4 of 4 as intended" in response.text

    def test_connectivity_page_no_data(self, client, mock_api_client):
        """Test the frontend's own rows still render, with a warning, when the API is unreachable."""
        mock_api_client.get_connectivity.return_value = None
        own = [_row("frontend-to-api", "Frontend", "API Server", "allow", "blocked")]

        with patch("app.routers.pages.api_client", mock_api_client), \
             patch("app.routers.pages.frontend_probes", AsyncMock(return_value=own)):
            response = client.get("/connectivity")

        assert response.status_code == 200
        assert "The API server could not be reached" in response.text
        assert "Broken" in response.text

    def test_each_flow_is_judged_against_its_policy(self, client, mock_api_client):
        """Test the verdicts: allowed and connected, denied and blocked, denied but open, allowed but blocked."""
        mock_api_client.get_connectivity.return_value = {
            "timestamp": "2026-11-24T00:00:00Z",
            "summary": {},
            "connections": [
                _row("api-to-db", "API Server", "PostgreSQL", "allow", "connected"),
                _row("adsb-to-db", "ADSB-Sync", "PostgreSQL", "deny", "blocked"),
                _row("adsb-to-model", "ADSB-Sync", "Language model", "deny", "connected"),
                _row("api-to-model", "API Server", "Language model", "allow", "blocked"),
            ],
        }

        with patch("app.routers.pages.api_client", mock_api_client), \
             patch("app.routers.pages.frontend_probes", AsyncMock(return_value=[])):
            response = client.get("/connectivity")

        assert "2 of 4 as intended" in response.text
        assert "1 Broken" in response.text
        assert "1 Not enforced" in response.text
        assert "Allowed flows are blocked: the app is broken" in response.text

    def test_each_flow_shows_the_rule_antrea_says_decides_it(self, client, mock_api_client):
        """Test a vDefend guardrail, the default deny, a flow to an address and a refusal each show."""
        mock_api_client.get_connectivity.return_value = {
            "timestamp": "2026-12-09T00:00:00Z",
            "summary": {},
            "connections": [
                _row("api-to-model", "API Server", "Language model", "allow", "connected"),
                _row("adsb-to-model", "ADSB-Sync", "Language model", "deny", "blocked"),
                _row("api-to-db", "API Server", "PostgreSQL", "allow", "connected"),
                _row("api-to-valkey", "API Server", "Valkey", "allow", "connected"),
            ],
        }
        mock_api_client.get_enforcement.return_value = {"available": True, "flows": {
            "api-to-model": {"point": "pod to pod", "layer": "vdefend", "tier": "nsx-category-application",
                             "policy": "a1b2c3", "rule": "llm-out", "rule_index": 0, "action": "Allow"},
            "adsb-to-model": {"point": "pod to pod", "layer": "default-deny", "tier": "baseline",
                              "policy": "planespotter-ai-default-deny", "rule": "default-deny-egress",
                              "rule_index": 0, "action": "Drop"},
            "api-to-db": {"point": "pod to address"},
            "api-to-valkey": {"error": "POST /apis/controlplane.antrea.io/v1beta2/networkpolicyevaluation: HTTP 403"},
        }}

        with patch("app.routers.pages.api_client", mock_api_client), \
             patch("app.routers.pages.frontend_probes", AsyncMock(return_value=[])):
            html = client.get("/connectivity").text

        assert "<code>llm-out</code>" in html
        assert "Allow, nsx-category-application" in html
        assert "Default deny: <code>planespotter-ai-default-deny</code>, Drop" in html
        assert "Antrea, pod to address" in html
        assert "HTTP 403" in html
        # The map draws the denied flow dashed in the verdict's colour, badged by its layer.
        assert 'stroke="var(--ps-green)" stroke-width="1.5" stroke-dasharray="5 4"' in html
        assert "ADSB-Sync → Language model: denied, blocked. Antrea, pod to pod: Default deny default-deny-egress (Drop)" in html
        assert ">V</text>" in html and ">D</text>" in html
        sent = mock_api_client.get_enforcement.call_args.args[0]
        assert [c["id"] for c in sent] == ["api-to-model", "adsb-to-model", "api-to-db", "api-to-valkey"]

    def test_the_page_says_when_antrea_was_not_asked(self, client, mock_api_client):
        """Test outside Kubernetes the page says why no rule is named, and when the API cannot say."""
        mock_api_client.get_connectivity.return_value = {
            "timestamp": "2026-12-09T00:00:00Z", "summary": {},
            "connections": [_row("api-to-db", "API Server", "PostgreSQL", "allow", "connected")],
        }
        mock_api_client.get_enforcement.return_value = {
            "available": False, "reason": "Not running in Kubernetes", "flows": {}}
        with patch("app.routers.pages.api_client", mock_api_client), \
             patch("app.routers.pages.frontend_probes", AsyncMock(return_value=[])):
            html = client.get("/connectivity").text
        assert "Antrea was not asked which rules decide the flows: Not running in Kubernetes." in html

        mock_api_client.get_enforcement.return_value = None
        with patch("app.routers.pages.api_client", mock_api_client), \
             patch("app.routers.pages.frontend_probes", AsyncMock(return_value=[])):
            html = client.get("/connectivity").text
        assert "The API server could not say which rules decide the flows." in html

    def test_the_request_shows_how_it_arrived(self, client, mock_api_client):
        """Test the page shows the forwarded headers a load balancer or ingress added."""
        with patch("app.routers.pages.api_client", mock_api_client), \
             patch("app.routers.pages.frontend_probes", AsyncMock(return_value=[])):
            response = client.get("/connectivity", headers={
                "X-Forwarded-For": "10.0.70.9", "X-Forwarded-Proto": "https"})

        assert "X-Forwarded-For <code>10.0.70.9</code>" in response.text
        assert "X-Forwarded-Proto <code>https</code>" in response.text
