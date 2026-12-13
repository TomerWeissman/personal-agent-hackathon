"""Host keys (PRD-widget R5, R2, R10): who may embed the widget, from which origins, in which mode.

Kept in a JSON file in the widget's data dir (hosts.json, mode 600). Read on every request, so a disabled or
rotated key stops working on the next request. A key looks like:
    {"hk_demo_local": {"name": "Local demo host", "secret": "<hex>", "origins": ["http://127.0.0.1:8894"],
                       "enabled": true, "mode": "dry_run_only", "limits": {}}}
`secret` signs "buy this link" URLs; it never goes to a browser.
"""

import hashlib
import hmac
import json
import re
import secrets
import time
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

KEY = re.compile(r"^hk_[A-Za-z0-9_]{4,64}$")
MODES = ("dry_run_only", "real_allowed")


class KeyRefused(Exception):
    """Unknown, disabled or wrongly used host key. Safe to show."""


@dataclass(frozen=True)
class Host:
    key: str
    name: str
    secret: str
    origins: tuple[str, ...]
    enabled: bool = True
    mode: str = "dry_run_only"
    limits: dict = field(default_factory=dict)

    def allows(self, origin: str | None) -> bool:
        normal = normalize_origin(origin)
        return bool(normal) and normal in self.origins


def normalize_origin(origin: str | None) -> str:
    """scheme://host[:port], lower case, default ports dropped. "" for anything else (including "null")."""
    if not origin or origin == "null":
        return ""
    parts = urlsplit(origin.strip())
    if parts.scheme not in ("http", "https") or not parts.hostname or parts.path not in ("", "/"):
        return ""
    port = parts.port
    default = (parts.scheme == "https" and port == 443) or (parts.scheme == "http" and port == 80)
    netloc = parts.hostname.lower() + ("" if port is None or default else f":{port}")
    return f"{parts.scheme}://{netloc}"


class HostKeys:
    def __init__(self, path: Path):
        self.path = Path(path)

    def _load(self) -> dict:
        try:
            return json.loads(self.path.read_text())
        except (OSError, ValueError):
            return {}

    def _save(self, data: dict) -> None:
        self.path.write_text(json.dumps(data, indent=1, sort_keys=True))
        self.path.chmod(0o600)

    def get(self, key: str | None) -> Host:
        """The enabled host for this key, or KeyRefused."""
        if not key or not KEY.match(key):
            raise KeyRefused("unknown host key")
        raw = self._load().get(key)
        if not raw:
            raise KeyRefused("unknown host key")
        host = Host(
            key=key, name=str(raw.get("name", "")), secret=str(raw.get("secret", "")),
            origins=tuple(o for o in (normalize_origin(x) for x in raw.get("origins") or []) if o),
            enabled=bool(raw.get("enabled", True)),
            mode=raw.get("mode") if raw.get("mode") in MODES else "dry_run_only",
            limits=dict(raw.get("limits") or {}),
        )  # fmt: skip
        if not host.enabled:
            raise KeyRefused("this host key is disabled")
        return host

    def add(self, name: str, origins: list[str], mode: str = "dry_run_only", key: str = "") -> str:
        data = self._load()
        key = key or "hk_" + secrets.token_urlsafe(12).replace("-", "_")
        data[key] = {"name": name, "secret": secrets.token_hex(32), "origins": origins, "enabled": True,
                     "mode": mode, "limits": {}}  # fmt: skip
        self._save(data)
        return key

    def set(self, key: str, **changes) -> None:
        data = self._load()
        if key not in data:
            raise KeyRefused("unknown host key")
        data[key].update(changes)
        self._save(data)


def sign_link(host: Host, product_url: str, expires_at: int) -> str:
    message = f"{host.key}\n{product_url}\n{expires_at}".encode()
    return hmac.new(host.secret.encode(), message, hashlib.sha256).hexdigest()


def check_link(
    host: Host, product_url: str, expires_at: str, signature: str, now: float | None = None
) -> None:
    """R2: a "buy this link" URL must be signed by the host and not expired."""
    try:
        expiry = int(expires_at)
    except (TypeError, ValueError):
        raise KeyRefused("this buy link is not valid") from None
    if expiry < (now if now is not None else time.time()):
        raise KeyRefused("this buy link has expired")
    if not host.secret or not hmac.compare_digest(sign_link(host, product_url, expiry), signature or ""):
        raise KeyRefused("this buy link is not valid")
