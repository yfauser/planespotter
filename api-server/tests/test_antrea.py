"""Tests for asking Antrea which rule decides each flow of the connectivity page."""
import json

import httpx
import pytest

from app.services.antrea import Antrea, layer, service_name

NS = "planespotter-ai"
SERVICES = {
    "valkey": {"spec": {"selector": {"app": "valkey"}}},
    "llm": {"spec": {"selector": {"app": "llm"}}},
    # The database's Service has no selector: an EndpointSlice points it at DSM's address.
    "postgres": {"spec": {}},
    "api-server": {"spec": {"selector": {"app": "api-server"}}},
}
PODS = {
    "app=valkey": [{"metadata": {"name": "valkey-7d9"}}],
    "app=llm": [{"metadata": {"name": "llm-old", "deletionTimestamp": "2026-12-09T00:00:00Z"}},
                {"metadata": {"name": "llm-5c4"}}],
    "app=api-server": [],
}
DENY = {"type": "AntreaClusterNetworkPolicy", "name": "planespotter-ai-default-deny"}
GUARDRAIL = {"type": "AntreaClusterNetworkPolicy", "name": "3f1c-planespotter-guardrails"}
POLICIES = {
    "planespotter-ai-default-deny": {"spec": {"tier": "baseline"}},
    "3f1c-planespotter-guardrails": {"spec": {"tier": "nsx-category-application"}},
}


def _account(tmp_path):
    (tmp_path / "token").write_text("token\n")
    (tmp_path / "namespace").write_text(NS)
    return tmp_path


def _api(answers, seen):
    """A Kubernetes API that answers each evaluation from answers, by source and destination pod."""

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path, request.headers.get("authorization")))
        path = request.url.path
        if path.startswith(f"/api/v1/namespaces/{NS}/services/"):
            name = path.rsplit("/", 1)[1]
            return httpx.Response(200, json=SERVICES[name]) if name in SERVICES else httpx.Response(404)
        if path == f"/api/v1/namespaces/{NS}/pods":
            assert request.url.params["fieldSelector"] == "status.phase=Running"
            return httpx.Response(200, json={"items": PODS[request.url.params["labelSelector"]]})
        if path == "/apis/controlplane.antrea.io/v1beta2/networkpolicyevaluation":
            body = json.loads(request.content)["request"]
            pair = (body["source"]["pod"]["name"], body["destination"]["pod"]["name"])
            assert body["source"]["pod"]["namespace"] == NS
            answer = answers[pair]
            if isinstance(answer, int):
                return httpx.Response(answer)
            return httpx.Response(201, json={"kind": "NetworkPolicyEvaluation",
                                             **({"response": answer} if answer else {})})
        if path.startswith("/apis/crd.antrea.io/v1beta1/clusternetworkpolicies/"):
            return httpx.Response(200, json=POLICIES[path.rsplit("/", 1)[1]])
        raise AssertionError(f"unexpected {request.method} {path}")

    return httpx.MockTransport(handle)


class TestLayer:
    def test_the_tier_says_whose_rule_it_is(self):
        assert layer("nsx-category-application", "Allow") == "vdefend"
        assert layer("nsx-category-emergency", "Drop") == "vdefend"
        assert layer("application", "Allow") == "app"
        assert layer("baseline", "Drop") == "default-deny"
        assert layer("baseline", "Allow") == "baseline"
        assert layer("securityops", "Allow") == "securityops"
        assert layer(None, None) == "none"

    def test_only_a_service_in_this_namespace_is_a_service(self):
        assert service_name("valkey", NS) == "valkey"
        assert service_name("llm.planespotter-ai.svc.cluster.local", NS) == "llm"
        assert service_name("llm.other.svc", NS) is None
        assert service_name("opensky-network.org", NS) is None
        assert service_name("10.0.70.139", NS) is None
        assert service_name(None, NS) is None


class TestDecide:
    @pytest.mark.asyncio
    async def test_each_flow_gets_the_rule_antrea_names_or_says_why_not(self, tmp_path):
        seen = []
        answers = {
            ("api-server-1", "llm-5c4"): {"networkPolicy": GUARDRAIL, "ruleIndex": 3,
                                          "rule": {"direction": "Out", "name": "llm-out", "action": "Allow"}},
            ("adsb-sync-1", "llm-5c4"): {"networkPolicy": DENY, "ruleIndex": 0,
                                         "rule": {"direction": "Out", "name": "default-deny-egress", "action": "Drop"}},
            ("frontend-1", "valkey-7d9"): None,
            ("api-server-1", "valkey-7d9"): 403,
        }
        antrea = Antrea(account=_account(tmp_path), transport=_api(answers, seen))

        got = await antrea.decide([
            {"id": "api-to-model", "pod": "api-server-1", "host": "llm"},
            {"id": "adsb-to-model", "pod": "adsb-sync-1", "host": "llm"},
            {"id": "frontend-to-valkey", "pod": "frontend-1", "host": "valkey"},
            {"id": "api-to-valkey", "pod": "api-server-1", "host": "valkey"},
            {"id": "api-to-db", "pod": "api-server-1", "host": "postgres"},
            {"id": "api-to-opensky", "pod": "api-server-1", "host": "opensky-network.org"},
            {"id": "frontend-to-api", "pod": "frontend-1", "host": "api-server"},
            {"id": "adsb-to-valkey", "pod": None, "host": "valkey"},
        ])

        assert got["api-to-model"] == {
            "point": "pod to pod", "source_pod": "api-server-1", "destination_pod": "llm-5c4",
            "layer": "vdefend", "tier": "nsx-category-application", "policy": "3f1c-planespotter-guardrails",
            "rule": "llm-out", "rule_index": 3, "direction": "Out", "action": "Allow"}
        assert got["adsb-to-model"]["layer"] == "default-deny"
        assert got["adsb-to-model"]["policy"] == "planespotter-ai-default-deny"
        assert got["frontend-to-valkey"] == {"point": "pod to pod", "source_pod": "frontend-1",
                                             "destination_pod": "valkey-7d9", "layer": "none"}
        assert got["api-to-valkey"] == {
            "error": "POST /apis/controlplane.antrea.io/v1beta2/networkpolicyevaluation: HTTP 403"}
        assert got["api-to-db"] == {"point": "pod to address", "source_pod": "api-server-1"}
        assert got["api-to-opensky"] == {"point": "pod to address", "source_pod": "api-server-1"}
        assert got["frontend-to-api"]["error"] == "No running pod behind the Service api-server"
        assert got["adsb-to-valkey"]["error"] == "No source pod given"
        # Every call carries the service account's token, and each Service and policy is read once.
        assert {auth for _, _, auth in seen} == {"Bearer token"}
        reads = [path for method, path, _ in seen if method == "GET"]
        assert reads.count(f"/api/v1/namespaces/{NS}/services/llm") == 1
        assert reads.count("/apis/crd.antrea.io/v1beta1/clusternetworkpolicies/planespotter-ai-default-deny") == 1

    @pytest.mark.asyncio
    async def test_an_unreachable_api_is_said_for_each_flow(self, tmp_path):
        def refuse(request):
            raise httpx.ConnectError("refused", request=request)

        antrea = Antrea(account=_account(tmp_path), transport=httpx.MockTransport(refuse))
        got = await antrea.decide([{"id": "api-to-valkey", "pod": "api-server-1", "host": "valkey"}])
        assert got["api-to-valkey"]["error"].startswith("The Kubernetes API could not be reached")

    def test_outside_kubernetes_it_is_not_available(self, tmp_path):
        assert Antrea(account=tmp_path).available() is False
        assert Antrea(account=_account(tmp_path)).available() is True


class TestEnforcementEndpoint:
    def test_outside_kubernetes_the_endpoint_says_so(self, client, tmp_path):
        from unittest.mock import patch
        with patch("app.routers.health.antrea", Antrea(account=tmp_path)):
            data = client.post("/api/v1/connectivity/enforcement",
                               json=[{"id": "api-to-db", "pod": "p", "host": "postgres"}]).json()
        assert data == {"available": False, "reason": "Not running in Kubernetes", "flows": {}}
