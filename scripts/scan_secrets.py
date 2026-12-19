#!/usr/bin/env python3
"""Repository secret scanner checking for leaked Telegram tokens or API keys."""

from __future__ import annotations

import os
import re
import sys
from typing import List, Tuple


ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

PATTERNS = (
    ("telegram_bot_token", re.compile(r"\b\d{8,12}:[A-Za-z0-9_-]{25,}\b")),
    ("sk_key", re.compile(r"\bsk-[A-Za-z0-9_-]{20,}\b")),
    ("xai_key", re.compile(r"\bxai-[A-Za-z0-9_-]{20,}\b")),
    ("github_pat", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b")),
)

SKIP_DIRS = {".git", "__pycache__", ".pytest_cache", "inbox"}
SKIP_FILES = {"config.json", "state.json", "bridge.log", ".heartbeat"}
TEST_ALLOWLIST_MARKERS = ("FAKE_TEST_TOKEN", "DUMMY_TOKEN", "FakeTestToken")


def scan_repo(root: str = ROOT_DIR) -> List[Tuple[str, int, str, str]]:
    hits: List[Tuple[str, int, str, str]] = []
    for cur_root, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for fname in sorted(files):
            if fname in SKIP_FILES:
                continue
            fpath = os.path.join(cur_root, fname)
            rel = os.path.relpath(fpath, root)
            try:
                with open(fpath, "r", encoding="utf-8", errors="ignore") as fh:
                    for lineno, line in enumerate(fh, 1):
                        if any(marker in line for marker in TEST_ALLOWLIST_MARKERS):
                            continue
                        for label, rx in PATTERNS:
                            for m in rx.finditer(line):
                                hits.append((rel, lineno, label, m.group(0)[:12] + "..."))
            except OSError:
                continue
    return hits


def main() -> int:
    hits = scan_repo()
    if not hits:
        print("[scan_secrets] CLEAN: 0 secret pattern hits.")
        return 0
    for rel, lineno, label, preview in hits:
        print(f"[HIT] {rel}:{lineno} ({label}) -> {preview}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
