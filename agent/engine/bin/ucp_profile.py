"""Our UCP agent profile (Shopify's agents docs, get-started/profile, read 2026-12-12): the JSON Shopify fetches from
the URL in our UCP-Agent header. Written to ~/ec/web-bot-auth/public/.well-known/ucp and served by
the landing instance (bin/run_landing.sh) as https://everything.dativon.com/.well-known/ucp (the path Shopify's examples use).

    bin/ucp_profile.py [--home ~/ec/web-bot-auth]

With our Web Bot Auth key present (bin/wba_key.py create), its public key goes in keys[] (the signed tier
verifies our request signatures with it). Public data only.
"""

import argparse
import json
import sys
from pathlib import Path

UCP_VERSION = "2026-08-25"


def profile(public_jwks: dict | None = None) -> dict:
    out = {
        "ucp": {
            "version": UCP_VERSION,
            "capabilities": {
                "dev.ucp.shopping.cart": [{"version": UCP_VERSION}],
                "dev.ucp.shopping.checkout": [{"version": UCP_VERSION}],
            },
        }
    }
    keys = (public_jwks or {}).get("keys") or []
    if keys:
        if any("d" in key for key in keys):
            raise SystemExit("refused: a private key part in the profile")
        out["keys"] = keys
    return out


def write(home: Path) -> Path:
    from everything_checkout.engine import web_bot_auth as wba

    jwks = None
    key_file = home / "key.pem"
    if key_file.exists():
        jwks = json.loads(wba.jwks_text(wba.load_private_key(key_file)))
    target = home / "public" / ".well-known" / "ucp"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(profile(jwks), indent=1))
    return target


def main(argv: list[str]) -> None:
    parser = argparse.ArgumentParser(description="Write our UCP agent profile")
    parser.add_argument("--home", type=Path, default=Path.home() / "ec" / "web-bot-auth")
    args = parser.parse_args(argv)
    print(f"wrote {write(args.home.expanduser())}")


if __name__ == "__main__":
    main(sys.argv[1:])
