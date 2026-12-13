"""Our own Web Bot Auth key (Tomer, 2026-12-11; never the company's live key).

    bin/wba_key.py create      a new Ed25519 key at ~/ec/web-bot-auth/key.pem (folder 700, file 600); refuses
                               to overwrite an existing key
    bin/wba_key.py directory   the public key directory: ~/ec/web-bot-auth/public/.well-known/
                               http-message-signatures-directory (the key set, JSON, public key only) and, beside
                               it, its signature headers (.headers.json), valid --days (default 30); re-run before
                               they expire. Served by the landing instance (bin/run_landing.sh, /.well-known).

Options: --home DIR (default ~/ec/web-bot-auth), --agent ORIGIN (default https://everything.dativon.com: where the
directory is served), --days N.
"""

import argparse
import json
import sys
import time
from pathlib import Path

from everything_checkout.engine import web_bot_auth as wba

DIRECTORY_NAME = "http-message-signatures-directory"


def paths(home: Path) -> tuple[Path, Path, Path]:
    public = home / "public" / ".well-known"
    return home / "key.pem", public / DIRECTORY_NAME, public / (DIRECTORY_NAME + ".headers.json")


def create(home: Path) -> str:
    key_file, _, _ = paths(home)
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    home.chmod(0o700)
    if key_file.exists():
        raise SystemExit(f"{key_file} already exists; not overwritten")
    key = wba.make_key_file(key_file)
    return f"made {key_file} (600); its key id is {wba.thumbprint(wba.public_x(key))}"


def directory(home: Path, agent: str, days: int, now: int | None = None) -> str:
    key_file, body_file, headers_file = paths(home)
    key = wba.load_private_key(key_file)
    body = wba.jwks_text(key)
    if '"d"' in body:  # the public key set only, never the private part
        raise SystemExit("refused: the key set would carry a private key")
    created = int(time.time()) if now is None else now
    expires = created + days * 86400
    signed = wba.directory_signature(key, wba.authority(agent), body.encode(), created, expires)
    body_file.parent.mkdir(parents=True, exist_ok=True)
    body_file.write_text(body)
    headers_file.write_text(json.dumps({**signed, "expires": expires}, sort_keys=True))
    return f"wrote {body_file} and its signature for {wba.authority(agent)}, valid until {time.strftime('%Y-%m-%d', time.gmtime(expires))}"


def main(argv: list[str]) -> None:
    parser = argparse.ArgumentParser(description="Our own Web Bot Auth key and public directory")
    parser.add_argument("command", choices=("create", "directory"))
    parser.add_argument("--home", type=Path, default=Path.home() / "ec" / "web-bot-auth")
    parser.add_argument("--agent", default="https://everything.dativon.com")
    parser.add_argument("--days", type=int, default=30)
    args = parser.parse_args(argv)
    if args.command == "create":
        print(create(args.home.expanduser()))
    else:
        print(directory(args.home.expanduser(), args.agent, args.days))


if __name__ == "__main__":
    main(sys.argv[1:])
