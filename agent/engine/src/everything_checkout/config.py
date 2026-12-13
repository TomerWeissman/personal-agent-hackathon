"""Settings, from environment variables only, so the same code runs on the Mac and on the Linux VPS.

EC_HOST         where the page listens (default 127.0.0.1; on the VPS reach it through an SSH tunnel)
EC_PORT         default 8765
EC_DATA_DIR     run history, recipes, screenshots (default ~/.everything_checkout)
EC_BROWSER_DIR  the warm browser's profile and HTTP cache (default <data dir>/browser)
EC_HEADLESS     1 (default) or 0 to watch the browser
EC_ALLOW_REAL   1 lets the page turn Dry run off and place real orders. Off by default.
"""

import os
from dataclasses import dataclass
from pathlib import Path

LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}


@dataclass(frozen=True)
class Config:
    host: str
    port: int
    data_dir: Path
    browser_dir: Path
    headless: bool
    allow_real: bool

    @classmethod
    def from_env(cls, env: dict | None = None) -> "Config":
        env = dict(os.environ if env is None else env)
        data = Path(env.get("EC_DATA_DIR") or Path.home() / ".everything_checkout").expanduser()
        browser = Path(env.get("EC_BROWSER_DIR") or data / "browser").expanduser()
        return cls(
            host=env.get("EC_HOST", "127.0.0.1"),
            port=int(env.get("EC_PORT", "8765")),
            data_dir=data,
            browser_dir=browser,
            headless=env.get("EC_HEADLESS", "1") != "0",
            allow_real=env.get("EC_ALLOW_REAL", "0") == "1",
        )

    def ensure_dirs(self) -> None:
        for path in (self.data_dir, self.browser_dir, self.data_dir / "recipes", self.data_dir / "shots"):
            path.mkdir(parents=True, exist_ok=True)
            path.chmod(0o700)
