"""The frontend's own rows of the connectivity page, probed from this pod: the one flow it
needs, to the API server, and the flows a micro-segmentation policy should deny it."""
import asyncio
import socket
import time
from urllib.parse import urlsplit
from app.config import settings


def address(url: str) -> tuple[str, int, str]:
    """A URL's host, port and protocol."""
    parts = urlsplit(url)
    secure = parts.scheme == "https"
    return parts.hostname, parts.port or (443 if secure else 80), "HTTPS" if secure else "HTTP"


async def probe(id: str, destination: str, host: str, port: int, protocol: str, policy: str,
                timeout: float = 2.0) -> dict:
    """Open and close one TCP connection, and report the flow with the policy for it."""
    start = time.monotonic()
    error = None
    try:
        _, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout)
        writer.close()
    except TimeoutError:
        error = "Connection timed out"
    except OSError as e:
        error = str(e) or type(e).__name__
    return {
        "id": id,
        "source": "Frontend",
        "pod": socket.gethostname(),
        "destination": destination,
        "host": host,
        "port": port,
        "protocol": protocol,
        "policy": policy,
        "status": "blocked" if error else "connected",
        "latency_ms": round((time.monotonic() - start) * 1000, 2),
        "error": error,
    }


async def frontend_probes() -> list[dict]:
    """Probe the frontend's flows concurrently: a firewall that drops a denied flow makes its
    probe wait out the whole timeout."""
    host, port, protocol = address(settings.api_server_url)
    probes = [probe("frontend-to-api", "API Server", host, port, protocol, "allow")]
    if settings.database_host:
        probes.append(probe("frontend-to-db", "PostgreSQL", settings.database_host,
                            settings.database_port, "TCP", "deny"))
    if settings.redis_host:
        probes.append(probe("frontend-to-valkey", "Valkey", settings.redis_host,
                            settings.redis_port, "TCP", "deny"))
    if settings.llm_base_url:
        host, port, protocol = address(settings.llm_base_url)
        probes.append(probe("frontend-to-model", "Language model", host, port, protocol, "deny"))
    return list(await asyncio.gather(*probes))


def verdict(connection: dict) -> str:
    """Whether a flow behaves as its policy says. A row without a policy is an allowed flow,
    as every flow was before policies were reported."""
    connected = connection["status"] == "connected"
    if connection.get("policy", "allow") == "deny":
        return "not enforced" if connected else "as intended"
    return "as intended" if connected else "broken"


def summarise(connections: list[dict]) -> dict:
    """Counts by verdict. Any broken flow means the app is broken; a denied flow that connects
    means the policy is not enforced."""
    verdicts = [verdict(c) for c in connections]
    broken = verdicts.count("broken")
    not_enforced = verdicts.count("not enforced")
    return {
        "total": len(verdicts),
        "as_intended": verdicts.count("as intended"),
        "broken": broken,
        "not_enforced": not_enforced,
        "status": "unhealthy" if broken else "degraded" if not_enforced else "healthy",
    }
