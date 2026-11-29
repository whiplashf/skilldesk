"""Recover missing prompt addition dates from local records and catalog history."""
from __future__ import annotations

import json
import subprocess
from functools import lru_cache
from pathlib import Path

CATALOG = "prompts/catalog.json"


def timestamp(value: object) -> float | None:
    # Keep malformed optional metadata out of browser dates.
    if isinstance(value, (float, int)) and not isinstance(value, bool) and 0 < value < 253402300800:
        return float(value)
    return None


def _git(project: Path, *args: str) -> bytes:
    return subprocess.check_output(["git", "-c", "protocol.allow=never", *args], cwd=project,
                                   stderr=subprocess.DEVNULL, timeout=5)


@lru_cache(maxsize=8)
def _first_additions(project: Path, tip: str, keys: frozenset[str]) -> dict[str, int]:
    versions = _git(project, "rev-list", "--full-history", "--date-order", "--reverse", "--timestamp",
                    tip, "--", CATALOG)
    dates = {}
    missing = set(keys)
    for line in versions.splitlines():
        when, commit = line.split()
        try:
            snapshot = json.loads(_git(project, "cat-file", "blob", f"{commit.decode('ascii')}:{CATALOG}"))
        except (ValueError, subprocess.CalledProcessError):
            continue
        items = snapshot.get("items") if isinstance(snapshot, dict) else None
        if not isinstance(items, dict):
            continue
        for key in missing.intersection(items):
            dates[key] = int(when)
            missing.remove(key)
        if not missing:
            break
    return dates


def first_additions(project: Path, keys: set[str]) -> dict[str, int]:
    if not keys or not (project / ".git").exists():
        return {}
    try:
        tip = _git(project, "rev-parse", "--verify", "HEAD").decode("ascii").strip()
        return _first_additions(project, tip, frozenset(keys))
    except (OSError, ValueError, subprocess.SubprocessError):
        return {}


def addition_dates(project: Path, entries: dict, history: dict) -> dict[str, float | None]:
    dates = {key: timestamp(info.get("createdAt")) or timestamp(history.get(key, {}).get("createdAt"))
             for key, info in entries.items()}
    missing = {key for key, date in dates.items() if date is None}
    commits = first_additions(project, missing)
    for key in missing:
        record = history.get(key, {})
        # Pre-upgrade revisions contain a known save time. After upgrade, None means the origin is unknown.
        local = timestamp(record.get("updatedAt")) if "createdAt" not in record else None
        dates[key] = min((date for date in (local, timestamp(commits.get(key))) if date is not None), default=None)
    return dates
