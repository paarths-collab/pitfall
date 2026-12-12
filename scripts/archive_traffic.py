"""Archive GitHub traffic and PyPI downloads to metrics/traffic.json.

GitHub only keeps 14 days of traffic, so this runs daily (see
.github/workflows/traffic-archive.yml) and merges each fetch into a
permanent history. It uses only the standard library so the workflow
needs no install step.

Usage:
  GITHUB_TOKEN=... python scripts/archive_traffic.py
  GITHUB_TOKEN=... python scripts/archive_traffic.py --out /tmp/traffic.json

The token must be allowed to read repository traffic: a fine-grained token
for this repository with "Administration: Read-only". The Actions
GITHUB_TOKEN cannot read traffic.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

REPO = os.environ.get("TRAFFIC_REPO", "paarths-collab/pitfall")
PYPI_PACKAGE = "github-pr-context-mcp"
ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUT = ROOT / "metrics" / "traffic.json"
LEGACY_CLONES = ROOT / "metrics" / "clone-traffic.json"

NOTES = {
    "clones": "GitHub /traffic/clones. 'uniques' is GitHub's per-day count; summing it across "
              "days double-counts repeat cloners. Agents, crawlers and fresh cloud sandboxes "
              "clone without visiting the page, so clones overstate human interest.",
    "views": "GitHub /traffic/views: page views on github.com, the closest signal to humans.",
    "referrers": "Top referrers over the 14 days before each snapshot date (not per day).",
    "paths": "Top pages over the 14 days before each snapshot date (not per day).",
    "pypi": "pypistats.org daily downloads without mirrors. Includes CI and bot installs.",
}


def _get_json(url: str, token: str | None = None) -> object:
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "traffic-archive"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.load(resp)


def fetch_github(token: str) -> dict:
    base = f"https://api.github.com/repos/{REPO}/traffic"
    clones = _get_json(f"{base}/clones", token)
    views = _get_json(f"{base}/views", token)
    return {
        "clones": {c["timestamp"][:10]: {"count": c["count"], "uniques": c["uniques"]}
                   for c in clones["clones"]},
        "views": {v["timestamp"][:10]: {"count": v["count"], "uniques": v["uniques"]}
                  for v in views["views"]},
        "referrers": _get_json(f"{base}/popular/referrers", token),
        "paths": _get_json(f"{base}/popular/paths", token),
    }


def fetch_pypi() -> dict:
    url = f"https://pypistats.org/api/packages/{PYPI_PACKAGE}/overall?mirrors=false"
    data = _get_json(url)
    return {row["date"]: {"downloads": row["downloads"]}
            for row in data["data"] if row["category"] == "without_mirrors"}


def merge_daily(history: dict, fresh: dict) -> dict:
    """Merge per-day counts, keeping the larger value of each field.

    A day's counts only grow as GitHub finishes counting it, so a later
    fetch never legitimately lowers a number; taking the max also keeps
    history safe if an API returns a partial window.
    """
    merged = {day: dict(vals) for day, vals in history.items()}
    for day, vals in fresh.items():
        old = merged.setdefault(day, {})
        for key, value in vals.items():
            old[key] = max(value, old.get(key, value))
    return dict(sorted(merged.items()))


def load(path: Path) -> dict:
    if path.exists():
        return json.loads(path.read_text())
    archive = {"repo": REPO, "clones": {}, "views": {}, "referrers": {}, "paths": {}, "pypi": {}}
    # Seed with the clone history track_growth.py exported before this archive existed.
    if LEGACY_CLONES.exists():
        legacy = json.loads(LEGACY_CLONES.read_text())
        archive["clones"] = {d["date"]: {"count": d["clones"], "uniques": d["unique_cloners"]}
                             for d in legacy.get("daily", [])}
    return archive


def summarize(archive: dict, today: str) -> str:
    def last14(series: dict, key: str) -> int:
        return sum(v.get(key, 0) for _, v in sorted(series.items())[-14:])

    lines = [
        f"## Traffic archive — {today}",
        "",
        "| Last 14 recorded days | Total | Sum of daily uniques |",
        "|---|---|---|",
        f"| Clones | {last14(archive['clones'], 'count')} | {last14(archive['clones'], 'uniques')} |",
        f"| Page views | {last14(archive['views'], 'count')} | {last14(archive['views'], 'uniques')} |",
    ]
    if archive["pypi"]:
        lines.append(f"| PyPI downloads | {last14(archive['pypi'], 'downloads')} | — |")
    lines += ["", f"Days of clone history: {len(archive['clones'])}, "
                  f"page-view history: {len(archive['views'])}."]
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = parser.parse_args()

    token = os.environ.get("GITHUB_TOKEN")
    if not token:
        print("GITHUB_TOKEN is not set. It needs read access to repository traffic.", file=sys.stderr)
        return 1

    archive = load(args.out)
    today = datetime.now(timezone.utc).date().isoformat()

    try:
        github = fetch_github(token)
    except urllib.error.HTTPError as err:
        print(f"GitHub traffic request failed: HTTP {err.code}. A 403 means the token "
              "lacks 'Administration: Read-only' on this repository.", file=sys.stderr)
        return 1

    archive["clones"] = merge_daily(archive["clones"], github["clones"])
    archive["views"] = merge_daily(archive["views"], github["views"])
    archive["referrers"][today] = github["referrers"]
    archive["paths"][today] = github["paths"]

    # PyPI is a bonus: pypistats rate-limits, and a miss today is backfilled tomorrow
    # because the endpoint returns ~180 days.
    try:
        archive["pypi"] = merge_daily(archive.get("pypi", {}), fetch_pypi())
    except (urllib.error.URLError, KeyError, ValueError) as err:
        print(f"Skipping PyPI stats this run: {err}", file=sys.stderr)

    archive["repo"] = REPO
    archive["updated_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    archive["notes"] = NOTES
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(archive, indent=2) + "\n")

    summary = summarize(archive, today)
    print(summary)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as fh:
            fh.write(summary + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
