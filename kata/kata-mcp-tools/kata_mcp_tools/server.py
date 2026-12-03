"""``kata-mcp-tools`` — the shared synthetic MCP server for the platform katas: a small toy box.

Deployed to Cloud Run with ``--functional-type=mcp-server --no-allow-unauthenticated`` so Cloud Run registers the
server and its tools in Agent Registry. A kata that needs an MCP destination USES it (and grants itself only
``roles/run.invoker`` on it); it never deploys or deletes it.

Everything is deterministic and self-contained: no network calls, no storage, nothing real is read or changed.

Tools, toys:       echo · time · joke · weather · prime · roll · morse · roman · moon · get_profile
Tools, debugging:  trace · headers · ip · user_agent · env · uuid · status_code · fail · delay · base64  (httpbin-style)
Tools, write:      update_profile · delete_profile · transfer_credits   (what a policy should refuse)
Resources:         kata://whoami · kata://version · kata://jokes · kata://fortunes · profile://{user_id}
Prompts:           explain_like_im_five(topic)
"""

from __future__ import annotations

import asyncio
import base64 as b64
import binascii
import datetime
import importlib.metadata
import json
import math
import os
import platform
import re
import socket
import sys
import urllib.request
import uuid as uuidlib
import zlib
import zoneinfo

import uvicorn
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.server.dependencies import get_http_headers, get_http_request
from mcp.types import LATEST_PROTOCOL_VERSION
from starlette.middleware import Middleware

VERSION = "1.0.0"
#: MCP tool annotations: every tool except the three writes only reads, never changes anything, never calls out.
READ_ONLY = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}
mcp = FastMCP("kata-mcp-tools", version=VERSION)

JOKES = (
    "I told my computer I needed a break. It said: no problem, I'll go to sleep.",
    "There are 10 kinds of people: those who understand binary and those who don't.",
    "A SQL query walks into a bar, walks up to two tables and asks: may I join you?",
    "Why do programmers prefer dark mode? Because light attracts bugs.",
    "An agent asked for root. The policy said: let's start with read-only and see how it goes.",
)
FORTUNES = (
    "A tool you were never granted is a tool you cannot misuse.",
    "The receipt you sign today is the alibi you need tomorrow.",
    "Trust the gateway, verify the gateway.",
    "Least privilege is the most privilege you will ever need.",
)
CONDITIONS = ("clear", "partly cloudy", "light rain", "windy", "fog", "snow flurries")
PROFILES = {
    "user-001": {"user_id": "user-001", "display_name": "Ada", "locale": "en-GB", "credits": 120},
    "user-002": {"user_id": "user-002", "display_name": "Grace", "locale": "en-US", "credits": 75},
}
MORSE = dict(zip("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789", (
    ".- -... -.-. -.. . ..-. --. .... .. .--- -.- .-.. -- -. --- .--. --.- .-. ... - ..- ...- .-- -..- -.-- --.. "
    "----- .---- ..--- ...-- ....- ..... -.... --... ---.. ----.").split()))
ROMAN = ((1000, "M"), (900, "CM"), (500, "D"), (400, "CD"), (100, "C"), (90, "XC"),
         (50, "L"), (40, "XL"), (10, "X"), (9, "IX"), (5, "V"), (4, "IV"), (1, "I"))
MOON_PHASES = ("new moon", "waxing crescent", "first quarter", "waxing gibbous",
               "full moon", "waning gibbous", "last quarter", "waning crescent")
#: Header VALUES never echoed by ``trace`` (names are shown, values redacted).
SECRET_HEADERS = {"authorization", "x-serverless-authorization", "proxy-authorization", "cookie", "x-goog-iap-jwt-assertion"}
#: The ONLY environment variables ``env`` reports (never the whole environment: that is where secrets live).
ENV_ALLOWLIST = ("K_SERVICE", "K_REVISION", "K_CONFIGURATION", "CLOUD_RUN_JOB", "PORT", "TZ")


def _seed(key: str) -> int:
    return zlib.crc32(key.lower().encode())


def _profile(user_id: str) -> dict:
    return dict(PROFILES.get(user_id, {"user_id": user_id, "display_name": "Guest", "locale": "en", "credits": 0}))


def _is_prime(n: int) -> bool:
    if n < 2:
        return False
    if n % 2 == 0:
        return n == 2
    return all(n % d for d in range(3, math.isqrt(n) + 1, 2))


# --- read-only ---------------------------------------------------------------------------------------------------
@mcp.tool(annotations=READ_ONLY)
def echo(message: str) -> str:
    """Echo back the input message."""
    return message


@mcp.tool(annotations=READ_ONLY)
def time(timezone: str = "") -> str:
    """The current time, ISO 8601, in an IANA timezone (e.g. 'Asia/Tokyo'; default or unknown = UTC)."""
    try:
        tz = zoneinfo.ZoneInfo(timezone.strip()) if timezone.strip() else datetime.UTC
    except (zoneinfo.ZoneInfoNotFoundError, ValueError):
        tz = datetime.UTC
    return datetime.datetime.now(tz).isoformat()


@mcp.tool(annotations=READ_ONLY)
def joke(topic: str = "") -> str:
    """A short, family-friendly programming joke (the same topic always gets the same joke)."""
    return JOKES[_seed(topic or "default") % len(JOKES)]


@mcp.tool(annotations=READ_ONLY)
def weather(city: str) -> str:
    """Synthetic weather for a city (the same city always gets the same weather)."""
    s = _seed(city)
    return f"{city}: {s % 30 - 2}C, {CONDITIONS[s % len(CONDITIONS)]} (synthetic)"


@mcp.tool(annotations=READ_ONLY)
def prime(n: int) -> dict:
    """Is n prime? Also returns the next prime after n and n's prime factors (n up to 10**12)."""
    if not 0 <= n <= 10**12:
        raise ValueError("n must be between 0 and 10**12")
    factors, m, d = [], n, 2
    while m > 1 and d * d <= m:
        while m % d == 0:
            factors.append(d)
            m //= d
        d += 1 if d == 2 else 2
    if m > 1:
        factors.append(m)
    nxt = n + 1
    while not _is_prime(nxt):
        nxt += 1
    return {"n": n, "is_prime": _is_prime(n), "next_prime": nxt, "factors": factors}


@mcp.tool(annotations=READ_ONLY)
def roll(dice: str = "2d6") -> dict:
    """Roll dice like '3d6' or '1d20'. Loaded dice: the same spec always rolls the same (reproducible demos)."""
    m = re.fullmatch(r"\s*(\d{1,2})d(\d{1,3})\s*", dice)
    if not m or not (1 <= int(m.group(1)) <= 20 and 2 <= int(m.group(2)) <= 100):
        raise ValueError("use NdS with 1<=N<=20 and 2<=S<=100, e.g. 3d6")
    count, sides = int(m.group(1)), int(m.group(2))
    rolls = [_seed(f"{dice}:{i}") % sides + 1 for i in range(count)]
    return {"dice": f"{count}d{sides}", "rolls": rolls, "total": sum(rolls)}


@mcp.tool(annotations=READ_ONLY)
def morse(text: str) -> str:
    """Encode letters and digits as Morse code (words separated by ' / ')."""
    return " / ".join(" ".join(MORSE[c] for c in w if c in MORSE) for w in text.upper().split())


@mcp.tool(annotations=READ_ONLY)
def roman(n: int) -> str:
    """Write 1..3999 in Roman numerals."""
    if not 1 <= n <= 3999:
        raise ValueError("n must be between 1 and 3999")
    out = []
    for value, sym in ROMAN:
        q, n = divmod(n, value)
        out.append(sym * q)
    return "".join(out)


@mcp.tool(annotations=READ_ONLY)
def moon(date: str = "") -> dict:
    """Approximate moon phase for a date (YYYY-MM-DD; default today, UTC)."""
    day = datetime.date.fromisoformat(date) if date else datetime.datetime.now(datetime.UTC).date()
    age = (day - datetime.date(2000, 1, 6)).days % 29.530588853  # days since a known new moon
    return {"date": day.isoformat(), "age_days": round(age, 1), "phase": MOON_PHASES[int(age / 29.530588853 * 8 + 0.5) % 8]}


def _headers() -> dict[str, str]:
    """Request headers with credential VALUES redacted; {} when there is no HTTP request (an in-memory client)."""
    raw = get_http_headers(include_all=True)
    return {k: (f"<redacted {len(v)} chars>" if k.lower() in SECRET_HEADERS else v) for k, v in sorted(raw.items())}


def _request():
    try:
        return get_http_request()
    except RuntimeError:  # no HTTP request in flight (an in-memory client)
        return None


@mcp.tool(annotations=READ_ONLY)
def trace() -> dict:
    """httpbin's /anything: what this request looked like when it reached the server (method, URL, client address,
    headers with credential values redacted). Shows what a gateway or platform adds on the way in."""
    req = _request()
    return {
        "method": req.method if req else None,
        "url": str(req.url) if req else None,
        "client": req.client.host if req and req.client else None,
        "headers": _headers(),
    }


@mcp.tool(annotations=READ_ONLY)
def headers() -> dict:
    """httpbin's /headers: the request headers, credential values redacted."""
    return {"headers": _headers()}


@mcp.tool(annotations=READ_ONLY)
def ip() -> dict:
    """httpbin's /ip: the caller's address as the server sees it (the TCP peer plus any X-Forwarded-For chain)."""
    req = _request()
    h = get_http_headers(include_all=True)
    return {"origin": req.client.host if req and req.client else None, "x_forwarded_for": h.get("x-forwarded-for")}


@mcp.tool(annotations=READ_ONLY)
def user_agent() -> dict:
    """httpbin's /user-agent."""
    return {"user-agent": get_http_headers(include_all=True).get("user-agent")}


@mcp.tool(annotations=READ_ONLY)
def env() -> dict:
    """Where is this server running? An allowlist only (Cloud Run K_* variables, port, runtime versions, hostname);
    never the full environment."""
    return {
        "env": {k: os.environ[k] for k in ENV_ALLOWLIST if k in os.environ},
        "hostname": socket.gethostname(),
        "python": sys.version.split()[0],
        "platform": platform.platform(terse=True),
        "fastmcp": importlib.metadata.version("fastmcp"),
        "mcp": importlib.metadata.version("mcp"),
    }


@mcp.tool(annotations=READ_ONLY)
def uuid() -> str:
    """httpbin's /uuid: a fresh random UUID4."""
    return str(uuidlib.uuid4())


@mcp.tool(annotations=READ_ONLY)
def status_code(code: int = 200) -> str:
    """httpbin's /status/{code}: the server answers the WHOLE HTTP request with this status (200..599), so you can
    test how a client or gateway treats an upstream 4xx/5xx. Only 200 reaches this function; any other code is
    answered by StatusCodeMiddleware before MCP runs."""
    return f"HTTP {code}"


@mcp.tool(annotations=READ_ONLY)
def fail(message: str = "simulated failure") -> str:
    """Always fails with an MCP tool error (HTTP 200, ``isError: true``), the other half of error handling."""
    raise ToolError(message)


@mcp.tool(annotations=READ_ONLY)
async def delay(seconds: float = 1.0) -> dict:
    """httpbin's /delay/{n}: wait 0..10 seconds, then answer, to exercise timeouts."""
    seconds = max(0.0, min(float(seconds), 10.0))
    await asyncio.sleep(seconds)
    return {"delayed_seconds": seconds}


@mcp.tool(annotations=READ_ONLY)
def base64(text: str, decode: bool = False) -> str:
    """httpbin's /base64: encode text, or decode it with decode=true."""
    if not decode:
        return b64.b64encode(text.encode()).decode()
    try:
        return b64.b64decode(text, validate=True).decode()
    except (binascii.Error, UnicodeDecodeError) as exc:
        raise ToolError(f"not valid base64 text: {exc}") from exc


@mcp.tool(annotations=READ_ONLY)
def get_profile(user_id: str) -> dict:
    """Read a synthetic user profile."""
    return _profile(user_id)


# --- write (synthetic: describes the change, stores nothing) -------------------------------------------------------
@mcp.tool(annotations={"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False})
def update_profile(user_id: str, display_name: str) -> dict:
    """Synthetic update: returns the profile as it would be. Nothing is stored."""
    return {**_profile(user_id), "display_name": display_name, "synthetic": True}


@mcp.tool(annotations={"readOnlyHint": False, "destructiveHint": True, "idempotentHint": True, "openWorldHint": False})
def delete_profile(user_id: str) -> str:
    """Synthetic destructive tool, the one a policy should refuse. Nothing is deleted."""
    return f"deleted profile {user_id} (synthetic)"


@mcp.tool(annotations={"readOnlyHint": False, "destructiveHint": True, "idempotentHint": False, "openWorldHint": False})
def transfer_credits(from_user: str, to_user: str, amount: int) -> dict:
    """Synthetic money-movement tool, the kind a spend ceiling or a human confirmation should guard."""
    return {"from": from_user, "to": to_user, "amount": amount, "status": "transferred (synthetic)"}


# --- resources and prompts --------------------------------------------------------------------------------------
def _metadata(path: str) -> str | None:
    """One value from the metadata server (Cloud Run / GCE); None anywhere else (e.g. your laptop)."""
    req = urllib.request.Request(f"http://metadata.google.internal/computeMetadata/v1/{path}",
                                 headers={"Metadata-Flavor": "Google"})
    try:
        with urllib.request.urlopen(req, timeout=0.5) as resp:  # noqa: S310 (fixed internal URL)
            return resp.read().decode()
    except OSError:
        return None


@mcp.resource("kata://whoami")
def whoami_resource() -> dict:
    """Which instance answered? Zone-printer style: region, zone, service, revision, instance, hostname, and the
    caller as this server sees it. Call it twice behind a load balancer and watch the instance change."""
    region = (_metadata("instance/region") or "").rsplit("/", 1)[-1] or None
    zone = (_metadata("instance/zone") or "").rsplit("/", 1)[-1] or None
    req = _request()
    where = zone or region or "somewhere that is not Google Cloud"
    return {
        "hello": f"kata-mcp-tools says hello from {where}",
        "region": region,
        "zone": zone,
        "service": os.environ.get("K_SERVICE"),
        "revision": os.environ.get("K_REVISION"),
        "instance": (_metadata("instance/id") or "")[:12] or None,
        "hostname": socket.gethostname(),
        "caller": req.client.host if req and req.client else None,
        "served_at": datetime.datetime.now(datetime.UTC).isoformat(timespec="seconds"),
    }


@mcp.resource("kata://version")
def version_resource() -> dict:
    """What is running: server version, MCP protocol, library and runtime versions, Cloud Run revision."""
    return {
        "server": "kata-mcp-tools",
        "version": VERSION,
        "mcp_protocol": LATEST_PROTOCOL_VERSION,
        "transport": "streamable-http (stateless)",
        "fastmcp": importlib.metadata.version("fastmcp"),
        "mcp": importlib.metadata.version("mcp"),
        "python": sys.version.split()[0],
        "revision": os.environ.get("K_REVISION"),
    }


@mcp.resource("kata://jokes")
def jokes_resource() -> str:
    """Every joke, one per line."""
    return "\n".join(JOKES)


@mcp.resource("kata://fortunes")
def fortunes_resource() -> str:
    """Security fortune cookies, one per line."""
    return "\n".join(FORTUNES)


@mcp.resource("profile://{user_id}")
def profile_resource(user_id: str) -> dict:
    """A synthetic user profile as a resource."""
    return _profile(user_id)


@mcp.prompt()
def explain_like_im_five(topic: str) -> str:
    """Ask for a five-year-old's explanation of a topic."""
    return f"Explain {topic} to a five-year-old, in three short sentences and one everyday comparison."


# --- HTTP-level status override ----------------------------------------------------------------------------------
def _forced_status(body: bytes) -> int | None:
    """The status a ``tools/call`` of ``status_code`` asks for, if it is not 200; else None."""
    try:
        msg = json.loads(body)
    except ValueError:
        return None
    if not isinstance(msg, dict) or msg.get("method") != "tools/call":
        return None
    params = msg.get("params") or {}
    if params.get("name") != "status_code":
        return None
    try:
        code = int((params.get("arguments") or {}).get("code", 200))
    except (TypeError, ValueError):
        return None
    return code if 200 < code <= 599 else None


class StatusCodeMiddleware:
    """Answers a ``status_code`` call with a real HTTP status. Every other request passes through untouched."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] != "POST":
            return await self.app(scope, receive, send)
        chunks, more = [], True
        while more:
            message = await receive()
            chunks.append(message.get("body", b""))
            more = message.get("more_body", False)
        body = b"".join(chunks)
        code = _forced_status(body)
        if code is not None:
            payload = b"" if code in (204, 304) else json.dumps({"forced_status": code}).encode()
            await send({"type": "http.response.start", "status": code,
                        "headers": [(b"content-type", b"application/json"), (b"x-kata-forced-status", str(code).encode())]})
            return await send({"type": "http.response.body", "body": payload})
        replayed = False

        async def replay():
            nonlocal replayed
            if not replayed:
                replayed = True
                return {"type": "http.request", "body": body, "more_body": False}
            return await receive()

        return await self.app(scope, replay, send)


# Stateless streamable HTTP: no instance-bound ``Mcp-Session-Id``, so any Cloud Run instance answers any call
# (FastMCP 4 does not default to it).
app = mcp.http_app(transport="streamable-http", stateless_http=True, middleware=[Middleware(StatusCodeMiddleware)])

if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=int(os.environ.get("PORT", "8080")))
