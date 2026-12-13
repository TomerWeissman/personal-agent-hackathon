"""The demo's problems at a glance: the last N runs that didn't end ok, and the visitor's reports, grouped by reason
and by store. Reads <data dir>/runs.jsonl and reports.jsonl (widget/runlog.py; no buyer data in them).

    bin/demo_bugs.py [N] [data dir]          (defaults: 20, ~/ec/demo-widget-data)
"""

import json
import sys
from collections import Counter
from pathlib import Path


def read(path: Path) -> list[dict]:
    if not path.exists():
        return []
    rows = []
    for line in path.read_text().splitlines():
        try:
            rows.append(json.loads(line))
        except ValueError:
            continue
    return rows


def summary(data_dir: Path, last: int = 20) -> str:
    runs = read(data_dir / "runs.jsonl")
    reports = read(data_dir / "reports.jsonl")
    bad = [r for r in runs if r.get("result") != "ok"][-last:]
    out = [
        f"{len(runs)} runs logged, {sum(r.get('result') == 'ok' for r in runs)} ok, {len(bad)} shown not ok",
        "",
    ]
    out.append(f"Last {len(bad)} runs that didn't end ok:")
    for r in bad:
        out.append(
            f"  {r.get('at', '')}  {r.get('store', ''):30.30}  {r.get('kind', ''):8} {r.get('result', ''):8} "
            f"{r.get('method', '') or '-':11} stage {r.get('stage', '') or '-'}: {r.get('reason', '')}"
        )
    out += ["", "By reason:"]
    for reason, count in Counter(r.get("reason", "")[:90] for r in bad).most_common():
        out.append(f"  {count:3}  {reason}")
    out += ["", "By store:"]
    for store, count in Counter(r.get("store", "") for r in bad).most_common():
        out.append(f"  {count:3}  {store}")
    out += ["", f"Reports ({len(reports)}):"]
    for rep in reports[-last:]:
        out.append(
            f"  {rep.get('at', '')}  {rep.get('store', '') or '-':30.30}  run {rep.get('run', '') or '-'}: {rep.get('note', '')}"
        )
    return "\n".join(out)


def main(argv: list[str]) -> None:
    last = int(argv[1]) if len(argv) > 1 else 20
    data_dir = Path(argv[2]).expanduser() if len(argv) > 2 else Path.home() / "ec" / "demo-widget-data"
    print(summary(data_dir, last))


if __name__ == "__main__":
    main(sys.argv)
