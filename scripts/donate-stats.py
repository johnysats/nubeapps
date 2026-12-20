#!/usr/bin/env python3
"""Figures for the donate page (images/donate/index.html) since a cutoff.

Prints apps and commits on main, plus the Claude Code tokens and active hours
spent on this repo after --since. Tokens and hours are increments: add them to
the figures already on the page, because transcripts older than the page's
cutoff were deleted and cannot be recounted.

    sudo python3 scripts/donate-stats.py --since 2026-09-03T00:48:35Z

sudo is needed to read the code-server container's transcripts.
"""
import argparse
import glob
import json
import os
import subprocess
from datetime import datetime

ROOTS = [
    "/home/ubuntu/.claude/projects",
    "/opt/stacks/code-server/config/.claude/projects",
]
GAP = 30 * 60  # longer pauses than this do not count as work
PRICE = 690 / 877  # US$ per million tokens, the rate the page already uses
REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def ts(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def git(*args):
    return subprocess.check_output(["git", "-C", REPO, *args], text=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", required=True, help="ISO timestamp of the page's current cutoff")
    ap.add_argument("--root", action="append", help="transcript root (repeatable)")
    a = ap.parse_args()
    since = ts(a.since)
    roots = a.root or ROOTS

    seen, tokens, hours, files = set(), 0, 0.0, 0
    for root in roots:
        for path in glob.glob(f"{root}/**/*.jsonl", recursive=True):
            # subagents run inside a parent session: their tokens count, their time does not
            is_sub = "/subagents/" in path
            stamps = []
            with open(path, errors="ignore") as f:
                for line in f:
                    try:
                        d = json.loads(line)
                    except ValueError:
                        continue
                    if "proyectos/umbrel" not in (d.get("cwd") or "") or not d.get("timestamp"):
                        continue
                    t = ts(d["timestamp"])
                    if t <= since:
                        continue
                    stamps.append(t)
                    m = d.get("message")
                    u = m.get("usage") if isinstance(m, dict) else None
                    # one response spans several lines with the same usage: count it once
                    key = (m.get("id") if u else None, d.get("requestId"))
                    if d.get("type") == "assistant" and u and key not in seen:
                        seen.add(key)
                        tokens += sum(u.get(k) or 0 for k in (
                            "input_tokens", "output_tokens",
                            "cache_creation_input_tokens", "cache_read_input_tokens"))
            if stamps:
                files += 1
            if stamps and not is_sub:
                stamps.sort()
                hours += sum(d for d in ((b - a).total_seconds() for a, b in zip(stamps, stamps[1:])) if d < GAP) / 3600

    apps = sum(1 for n in git("ls-tree", "--name-only", "main").split() if n.startswith("nubeapps-"))
    commits = int(git("rev-list", "--count", "main"))
    new_commits = int(git("rev-list", "--count", f"--since={a.since}", "main"))

    print(f"apps on main:        {apps}")
    print(f"commits on main:     {commits} ({new_commits} since cutoff)")
    print(f"tokens since cutoff: {tokens / 1e6:.1f} M  (≈ US${tokens / 1e6 * PRICE:.0f})")
    print(f"hours since cutoff:  {hours:.1f} h")
    print(f"transcripts read:    {files}")


if __name__ == "__main__":
    main()
