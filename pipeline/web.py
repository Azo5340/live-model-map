"""HTTP helpers shared by the check-up, its sources and the evaluation."""

import http.client
import json
import ssl
import urllib.request

try:
    import certifi
    SSL_CONTEXT = ssl.create_default_context(cafile=certifi.where())
except ImportError:
    SSL_CONTEXT = ssl.create_default_context()

USER_AGENT = "live-model-map/0.1"

# What a request can raise: connection, TLS and HTTP status errors (all OSError),
# a connection dropped mid-reply (HTTPException), and a body that isn't valid
# UTF-8 or JSON (ValueError).
NETWORK_ERRORS = (OSError, http.client.HTTPException, ValueError)


def fetch(url: str, timeout: float, data: bytes | None = None, headers: dict | None = None) -> bytes:
    """The response body; POSTs when data is given."""
    request = urllib.request.Request(url, data=data, headers={"User-Agent": USER_AGENT, **(headers or {})})
    with urllib.request.urlopen(request, timeout=timeout, context=SSL_CONTEXT) as resp:
        return resp.read()


def get_json(url: str, timeout: float = 30, headers: dict | None = None):
    return json.loads(fetch(url, timeout, headers=headers))
