"""Which network policy rule decides each flow of the connectivity page, as Antrea answers it.

Antrea applies policy at each pod's own port on its node's Open vSwitch, so a flow between two pods
meets the rules of both, whichever nodes they run on. Its NetworkPolicyEvaluation API (Antrea 2.0)
names the one rule that decides traffic from one pod to another, and the tier of that rule's policy
says whose rule it is: vDefend's, which NSX pushes into the nsx-category tiers, the app's own, or
the platform's default deny in the baseline tier. It answers for pods only, so a flow to an address
or a name outside the cluster gets no rule.

Plain HTTP with the pod's service account, as llm.py talks to the model, so the image needs no
Kubernetes client.
"""
import asyncio
import ssl
from pathlib import Path

import httpx

ACCOUNT = Path("/var/run/secrets/kubernetes.io/serviceaccount")
API = "https://kubernetes.default.svc"
EVALUATION = "/apis/controlplane.antrea.io/v1beta2/networkpolicyevaluation"
POLICY_PATHS = {
    "AntreaClusterNetworkPolicy": "/apis/crd.antrea.io/v1beta1/clusternetworkpolicies/{name}",
    "AntreaNetworkPolicy": "/apis/crd.antrea.io/v1beta1/namespaces/{namespace}/networkpolicies/{name}",
}


def layer(tier: str | None, action: str | None) -> str:
    """Whose rule decides a flow, from the tier of its policy; none when no rule applies."""
    if tier is None:
        return "none"
    if tier.startswith("nsx-category-"):
        return "vdefend"
    if tier == "application":
        return "app"
    if tier == "baseline" and action in ("Drop", "Reject"):
        return "default-deny"
    return tier


def service_name(host: str | None, namespace: str) -> str | None:
    """The Service a host names in this namespace, by short or cluster name; None for any other."""
    if not host:
        return None
    parts = host.rstrip(".").split(".")
    if len(parts) == 1:
        return parts[0]
    if len(parts) >= 3 and parts[1] == namespace and parts[2] == "svc":
        return parts[0]
    return None


class Antrea:
    """Asks Antrea, through the Kubernetes API, which rule decides each flow."""

    def __init__(self, account: Path = ACCOUNT, transport: httpx.AsyncBaseTransport | None = None):
        self._account = account
        self._transport = transport

    def available(self) -> bool:
        """Whether this pod has a service account to ask with: not so outside Kubernetes."""
        return (self._account / "token").is_file()

    async def decide(self, flows: list[dict]) -> dict[str, dict]:
        """Each flow's deciding rule by its id. A flow takes its source pod and destination host."""
        namespace = (self._account / "namespace").read_text().strip()
        token = (self._account / "token").read_text().strip()
        # The token is read on every call: the kubelet rotates it in place.
        options = ({"transport": self._transport} if self._transport
                   else {"verify": ssl.create_default_context(cafile=str(self._account / "ca.crt"))})
        async with httpx.AsyncClient(base_url=API, headers={"Authorization": f"Bearer {token}"},
                                     timeout=5.0, **options) as client:
            pods: dict[str, asyncio.Task] = {}
            tiers: dict[tuple, asyncio.Task] = {}

            def pod_behind(host):
                if host not in pods:
                    pods[host] = asyncio.ensure_future(self._pod_behind(client, namespace, host))
                return pods[host]

            def tier_of(policy):
                key = (policy.get("type"), policy.get("namespace"), policy.get("name"))
                if key not in tiers:
                    tiers[key] = asyncio.ensure_future(self._tier(client, policy))
                return tiers[key]

            async def one(flow):
                try:
                    return await self._decide(client, namespace, flow, pod_behind, tier_of)
                except httpx.HTTPStatusError as e:
                    return {"error": f"{e.request.method} {e.request.url.path}: HTTP {e.response.status_code}"}
                except httpx.HTTPError as e:
                    return {"error": f"The Kubernetes API could not be reached: {e!r}"}

            results = await asyncio.gather(*(one(f) for f in flows))
        return {flow["id"]: result for flow, result in zip(flows, results)}

    async def _decide(self, client, namespace, flow, pod_behind, tier_of) -> dict:
        destination = await pod_behind(flow.get("host"))
        if destination is None:
            return {"point": "pod to address", "source_pod": flow.get("pod")}
        if destination == "":
            return {"point": "pod to pod", "source_pod": flow.get("pod"),
                    "error": f"No running pod behind the Service {flow.get('host')}"}
        if not flow.get("pod"):
            return {"point": "pod to pod", "destination_pod": destination, "error": "No source pod given"}
        decided = {"point": "pod to pod", "source_pod": flow["pod"], "destination_pod": destination}
        response = await client.post(EVALUATION, json={
            "apiVersion": "controlplane.antrea.io/v1beta2",
            "kind": "NetworkPolicyEvaluation",
            "request": {
                "source": {"pod": {"namespace": namespace, "name": flow["pod"]}},
                "destination": {"pod": {"namespace": namespace, "name": destination}},
            },
        })
        response.raise_for_status()
        # No response at all when no rule selects the flow: Kubernetes then allows it.
        answer = response.json().get("response")
        if not answer:
            return {**decided, "layer": "none"}
        policy, rule = answer.get("networkPolicy") or {}, answer.get("rule") or {}
        tier = await tier_of(policy)
        return {
            **decided,
            "layer": layer(tier, rule.get("action")),
            "tier": tier,
            "policy": policy.get("name"),
            "rule": rule.get("name") or None,
            "rule_index": answer.get("ruleIndex", 0),
            "direction": rule.get("direction"),
            "action": rule.get("action"),
        }

    @staticmethod
    async def _pod_behind(client, namespace, host) -> str | None:
        """A running pod of the Service host names; None when it names no Service with a
        selector, and empty when that Service has no pod running."""
        name = service_name(host, namespace)
        if name is None:
            return None
        response = await client.get(f"/api/v1/namespaces/{namespace}/services/{name}")
        if response.status_code == 404:
            return None
        response.raise_for_status()
        # A Service without a selector, such as the one in front of the database, has addresses
        # behind it, not pods.
        selector = (response.json().get("spec") or {}).get("selector") or {}
        if not selector:
            return None
        response = await client.get(f"/api/v1/namespaces/{namespace}/pods", params={
            "labelSelector": ",".join(f"{k}={v}" for k, v in sorted(selector.items())),
            "fieldSelector": "status.phase=Running",
        })
        response.raise_for_status()
        running = [p["metadata"]["name"] for p in response.json().get("items", [])
                   if not p["metadata"].get("deletionTimestamp")]
        return min(running) if running else ""

    @staticmethod
    async def _tier(client, policy) -> str | None:
        kind = policy.get("type")
        if kind == "K8sNetworkPolicy":
            return "kubernetes"
        path = POLICY_PATHS.get(kind)
        if path is None:
            return kind
        response = await client.get(path.format(namespace=policy.get("namespace"), name=policy.get("name")))
        response.raise_for_status()
        return (response.json().get("spec") or {}).get("tier") or "application"
