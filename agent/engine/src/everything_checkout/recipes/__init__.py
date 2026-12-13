"""Recipe cache, one JSON file per store domain: what worked last time, so the next purchase skips discovery.

Holds only store facts (tier, lookup route, whether prefill works, selectors, frame names, confirmation
pattern, back-off until). Never buyer or card data.
"""

import json
import re
import time
from pathlib import Path

SAFE = re.compile(r"[^a-z0-9.-]")


class Recipes:
    def __init__(self, folder: Path):
        self.folder = Path(folder)
        self.folder.mkdir(parents=True, exist_ok=True)

    def _path(self, domain: str) -> Path:
        return self.folder / f"{SAFE.sub('_', domain.lower())}.json"

    def get(self, domain: str) -> dict:
        try:
            return json.loads(self._path(domain).read_text())
        except (OSError, ValueError):
            return {}

    def update(self, domain: str, **facts) -> dict:
        recipe = {**self.get(domain), **facts, "updated": int(time.time())}
        self._path(domain).write_text(json.dumps(recipe, indent=1, sort_keys=True))
        return recipe

    def count_fallback(self, domain: str, method: str, why: str) -> None:
        """Per store and across all stores: which rung got stuck and why. The most used cases are the next
        old-engine handling to port into the fast path."""
        case = f"{method}: {why[:80]}"
        recipe = self.get(domain)
        counts = {**recipe.get("fallbacks", {})}
        counts[case] = counts.get(case, 0) + 1
        self.update(domain, fallbacks=counts)
        totals = self.get("_all_stores")
        all_counts = {**totals.get("fallbacks", {})}
        all_counts[case] = all_counts.get(case, 0) + 1
        self.update("_all_stores", fallbacks=all_counts)

    def back_off(self, domain: str, seconds: int, why: str) -> None:
        self.update(domain, blocked_until=int(time.time()) + seconds, blocked_why=why)

    def blocked(self, domain: str) -> str:
        recipe = self.get(domain)
        if recipe.get("blocked_until", 0) > time.time():
            return recipe.get("blocked_why", "the store asked us to slow down")
        return ""
