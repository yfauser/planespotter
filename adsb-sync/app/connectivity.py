import json
import socket
import time
import threading
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlsplit
from http.server import HTTPServer, BaseHTTPRequestHandler
from prometheus_client import generate_latest, CONTENT_TYPE_LATEST
from app.config import settings


def check_tcp_connection(host: str, port: int, timeout: float = 2.0) -> dict:
    """Test TCP connectivity to a host:port."""
    start = time.time()
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(timeout)
        result = sock.connect_ex((host, port))
        latency = (time.time() - start) * 1000
        sock.close()
        return {
            "connected": result == 0,
            "latency_ms": round(latency, 2),
            "error": None if result == 0 else f"Connection refused (code: {result})",
        }
    except socket.timeout:
        return {
            "connected": False,
            "latency_ms": round((time.time() - start) * 1000, 2),
            "error": "Connection timed out",
        }
    except socket.gaierror as e:
        return {
            "connected": False,
            "latency_ms": round((time.time() - start) * 1000, 2),
            "error": f"DNS resolution failed: {e}",
        }
    except Exception as e:
        return {
            "connected": False,
            "latency_ms": round((time.time() - start) * 1000, 2),
            "error": str(e),
        }


def model_address() -> tuple[str, int, str] | None:
    """The language model's host, port and protocol, from LLM_BASE_URL; None when it is unset."""
    if not settings.llm_base_url:
        return None
    url = urlsplit(settings.llm_base_url)
    secure = url.scheme == "https"
    return url.hostname, url.port or (443 if secure else 80), "HTTPS" if secure else "HTTP"


def probe(id: str, destination: str, host: str, port: int, protocol: str, policy: str,
          timeout: float = 2.0) -> dict:
    """Probe one flow from ADSB-Sync and report it with the policy for it."""
    result = check_tcp_connection(host, port, timeout=timeout)
    return {
        "id": id,
        "source": "ADSB-Sync",
        "pod": socket.gethostname(),
        "destination": destination,
        "host": host,
        "port": port,
        "protocol": protocol,
        "policy": policy,
        "status": "connected" if result["connected"] else "blocked",
        "latency_ms": result["latency_ms"],
        "error": result["error"],
    }


def get_connectivity():
    """Test ADSB-Sync's outbound connections: the two it needs, and the ones policy denies it."""
    flows = [
        ("adsb-to-valkey", "Valkey", settings.redis_host, settings.redis_port, "TCP", "allow", 2.0),
        ("adsb-to-opensky", "OpenSky Network", "opensky-network.org", 443, "HTTPS", "allow", 5.0),
    ]
    if settings.database_host:
        flows.append(("adsb-to-db", "PostgreSQL", settings.database_host, settings.database_port,
                      "TCP", "deny", 2.0))
    model = model_address()
    if model:
        host, port, protocol = model
        flows.append(("adsb-to-model", "Language model", host, port, protocol, "deny", 2.0))

    # Concurrently: a firewall that drops a denied flow makes its probe wait out the timeout, and
    # in sequence the probes would outlast the API server's request for this list.
    with ThreadPoolExecutor(max_workers=len(flows)) as pool:
        return list(pool.map(lambda flow: probe(*flow), flows))


class CustomHandler(BaseHTTPRequestHandler):
    """HTTP handler serving Prometheus metrics and connectivity endpoint."""

    def do_GET(self):
        if self.path == "/metrics":
            output = generate_latest()
            self.send_response(200)
            self.send_header("Content-Type", CONTENT_TYPE_LATEST)
            self.end_headers()
            self.wfile.write(output)
        elif self.path == "/connectivity":
            connections = get_connectivity()
            body = json.dumps(connections).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_response(404)
            self.end_headers()

    def log_message(self, format, *args):
        """Suppress default request logging."""
        pass


def start_custom_server(port: int):
    """Start a threaded HTTP server for metrics and connectivity."""
    server = HTTPServer(("0.0.0.0", port), CustomHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
