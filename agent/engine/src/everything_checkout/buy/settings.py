"""The page's settings: its own env file and data folder under ~/ec/buy-data (PRD R26), never anything of
checkout.dativon.com's. The env file is parsed here (KEY=VALUE lines), read again for the kill switch on every
Pay (R20), and refused if anyone but this login can read it."""

import os
import stat
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_DIR = Path.home() / "ec" / "buy-data"
PORT = 8895


class SettingsError(Exception):
    pass


def private(path: Path) -> bool:
    """Owned by this login, not readable or writable by group or others."""
    info = path.stat()
    return info.st_uid == os.getuid() and not info.st_mode & (stat.S_IRWXG | stat.S_IRWXO)


def read_env(path: Path) -> dict[str, str]:
    if not path.exists():
        return {}
    if not private(path):
        raise SettingsError(f"{path} must be mode 600 and this login's own (chmod 600 {path})")
    values = {}
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, _, value = line.partition("=")
        values[name.strip()] = value.strip().strip("'\"")
    return values


@dataclass
class Settings:
    data_dir: Path = DEFAULT_DIR
    env: dict = field(default_factory=dict)
    port: int = PORT

    @property
    def env_file(self) -> Path:
        return self.data_dir / "buy.env"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "buy.db"

    @property
    def flag_file(self) -> Path:
        return self.data_dir / "real-orders-on"

    @property
    def lock_file(self) -> Path:
        return self.data_dir / "real-order.lock"

    @property
    def browser_dir(self) -> Path:
        return self.data_dir / "browser"

    @property
    def engine_dir(self) -> Path:
        return self.data_dir / "engine"

    @property
    def public_url(self) -> str:
        return self.env.get("EC_BUY_PUBLIC_URL", f"http://127.0.0.1:{self.port}").rstrip("/")

    @property
    def local(self) -> bool:
        return self.public_url.startswith(("http://127.0.0.1", "http://localhost"))

    @classmethod
    def load(cls, data_dir: Path | None = None) -> "Settings":
        data_dir = Path(data_dir or os.environ.get("EC_BUY_DATA") or DEFAULT_DIR)
        data_dir.mkdir(parents=True, exist_ok=True)
        data_dir.chmod(0o700)
        settings = cls(data_dir=data_dir)
        settings.env = read_env(settings.env_file)
        return settings

    def handoff_switch_on(self) -> bool:
        """The buyer hand-off's own switch (docs/PRD-buyer-handoff.md R12): EC_BUY_HANDOFF=1 in the env file, read
        now. Off by default."""
        try:
            env = read_env(self.env_file)
        except (OSError, SettingsError):
            return False
        return env.get("EC_BUY_HANDOFF") == "1"

    def real_switch_on(self) -> bool:
        """R20: read now, not at start. EC_BUY_REAL=1 in the env file AND the flag file."""
        try:
            env = read_env(self.env_file)
        except (OSError, SettingsError):
            return False
        return env.get("EC_BUY_REAL") == "1" and self.flag_file.exists()
