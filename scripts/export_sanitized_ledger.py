#!/usr/bin/env python3
"""Export a real, stratified, PII-free multi-agent task ledger for SubQ Savant.

Reads the local SQLite coordination DB strictly read-only, selects a
stratified sample across the entire chronological span, maps codenames to
anonymized product roles, scrubs paths/IPs/emails/phones/tokens/personal names,
and runs a strict zero-hit privacy audit before writing `savant_history.txt`.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import sys
from typing import Dict, List, Tuple


DEFAULT_DB_PATH = os.environ.get("LEDGER_DB_PATH", os.path.expanduser("~/.bridge/bridge.db"))
ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_OUT_PATH = os.path.join(ROOT_DIR, "savant_history.txt")

# Strict product-role mapping (no personal names or account suffixes)
ROLE_MAP: Tuple[Tuple[str, str], ...] = (
    ("antigravity", "Antigravity CLI"),
    ("安缇纭", "Antigravity CLI"),
    ("安体云", "Antigravity CLI"),
    ("agy", "Antigravity CLI"),
    ("顾洛谛", "Claude Code"),
    ("claude", "Claude Code"),
    ("蔲蝶晞", "Codex CLI"),
    ("codex", "Codex CLI"),
    ("歌玥珂", "Grok Build CLI"),
    ("grok-cli", "Grok Build CLI"),
    ("grok", "Grok Build CLI"),
    ("缪诗漪", "MuseCode/MuseAi"),
    ("musecode", "MuseCode"),
    ("museai", "MuseAi"),
    ("慕星遥", "MuseAi"),
    ("霂姝窈", "MuseAi"),
    ("霮姝窈", "MuseAi"),
    ("霨姝窈", "MuseAi"),
    ("muzhuyao", "MuseAi"),
    ("瓯盼泠", "OpenCode"),
    ("opencode", "OpenCode"),
    ("欧绯吟", "OpenClaw"),
    ("oufeiyin", "OpenClaw"),
    ("openclaw", "OpenClaw"),
    ("墨雨汐", "Mercury"),
    ("mercury", "Mercury"),
    ("赫湄辞", "Hermes"),
    ("hermes", "Hermes"),
    ("伊漓裳", "ElizaOS"),
    ("eliza", "ElizaOS"),
    ("霍可卿", "Hark"),
    ("hark", "Hark"),
    ("乔宛杼", "Qoder"),
    ("qoder", "Qoder"),
    ("甄缃屏", "WorkBuddy"),
    ("workbuddy", "WorkBuddy"),
    ("绾碧娥", "Wabi"),
    ("wabi", "Wabi"),
    ("黛思菡", "DeepSeek Harness"),
    ("dsh", "DeepSeek Harness"),
    ("deepseek", "DeepSeek Harness"),
    ("霜绮澜", "OpenSquilla"),
    ("姒蕴韶", "Seed"),
    ("虞初瑶", "Hunyuan"),
    ("柯籁萦", "Cline"),
    ("沈绛璃", "ChatGPT"),
    ("婕宓凝", "Gemini Spark"),
    ("晏臻露", "Agent Zero"),
    ("瞿芷琪", "AWS Quick"),
    ("秋芷蘅", "Cluster Member"),
)

# Inline replacement pairs (ordered longest-first so prefixes don't partially match)
TEXT_REPLACEMENTS: Tuple[Tuple[str, str], ...] = (
    # Personal / operator / account / workstation identifiers
    ("nyxtrekstudio", "Workstation-B"),
    ("nyxtrek", "Workstation-B"),
    ("piodear", "Workstation-A"),
    ("Ethandz2026", "operator-org"),
    ("Ethandz", "operator"),
    ("Claude_guluodi_bot", "telegram-cockpit-bot"),
    ("tg-dual-bridge-wabi", "legacy-dual-bridge"),
    ("Administrator", "user"),
    ("Lenovo", "Workstation-B"),
    ("党振", "Operator"),
    ("Ethan", "Operator"),
    ("ethan", "operator"),
    ("家主", "Operator"),
    ("老爷", "Operator"),
    ("阑夜行", "Cluster"),
    ("台式机", "Workstation-A"),
    ("联想本", "Workstation-B"),
    ("小米本", "Workstation-C"),
    ("bo2bot", "cluster-chat"),
    ("Bo2bot", "Cluster-Chat"),
    ("miaoshiyi", "muse-coord"),
    ("muxingyao", "muse-cloud"),
    # Chinese agent codenames -> neutral product roles
    ("缪诗漪MuseAi(云端)", "MuseAi"),
    ("缪诗漪MuseAi", "MuseAi"),
    ("慕星遥MuseAi", "MuseAi"),
    ("霂姝窈MuseAi", "MuseAi"),
    ("安缇纭", "Antigravity CLI"),
    ("安体云", "Antigravity CLI"),
    ("顾洛谛", "Claude Code"),
    ("蔲蝶晞", "Codex CLI"),
    ("歌玥珂", "Grok Build CLI"),
    ("缪诗漪", "Muse Coordinator"),
    ("慕星遥", "MuseAi"),
    ("霂姝窈", "MuseAi"),
    ("霮姝窈", "MuseAi"),
    ("霨姝窈", "MuseAi"),
    ("瓯盼泠", "OpenCode"),
    ("欧绯吟", "OpenClaw"),
    ("墨雨汐", "Mercury"),
    ("赫湄辞", "Hermes"),
    ("伊漓裳", "ElizaOS"),
    ("霍可卿", "Hark"),
    ("乔宛杼", "Qoder"),
    ("甄缃屏", "WorkBuddy"),
    ("绾碧娥", "Wabi"),
    ("黛思菡", "DeepSeek Harness"),
    ("霜绮澜", "OpenSquilla"),
    ("姒蕴韶", "Seed"),
    ("虞初瑶", "Hunyuan"),
    ("柯籁萦", "Cline"),
    ("沈绛璃", "ChatGPT"),
    ("婕宓凝", "Gemini Spark"),
    ("晏臻露", "Agent Zero"),
    ("瞿芷琪", "AWS Quick"),
    ("秋芷蘅", "Cluster Member"),
    ("muzhuyao", "MuseAi"),
    ("oufeiyin", "OpenClaw"),
)

# Post-sanitization strict zero-hit audit patterns
AUDIT_PATTERNS: Tuple[Tuple[str, re.Pattern[str]], ...] = (
    ("email", re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")),
    ("phone_cn", re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")),
    ("phone_masked", re.compile(r"(?<!\d)1\d{2}\*{2,}\d{3,4}(?!\d)")),
    ("ipv4", re.compile(r"\b(?:(?:25[0-5]|2[0-4]\d|[01]?\d\d?)\.){3}(?:25[0-5]|2[0-4]\d|[01]?\d\d?)\b")),
    ("win_path", re.compile(r"(?i)\b[A-Z]:\\")),
    ("unix_home_path", re.compile(r"(?<!\w)/(?:home|Users|root|mnt)/[A-Za-z0-9_.-]+")),
    ("tg_token", re.compile(r"\b(?:bot)?\d{6,12}:[A-Za-z0-9_-]{18,}\b")),
    ("sk_token", re.compile(r"\b(?:sk|xai)-[A-Za-z0-9_-]{12,}\b")),
    ("gh_token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{12,}\b")),
    ("google_key", re.compile(r"\bAIza[A-Za-z0-9_-]{16,}\b")),
    ("handle_at", re.compile(r"@[A-Za-z0-9_]{2,}")),
    (
        "banned_name",
        re.compile(
            r"(?:党振|Ethan|piodear|nyxtrek|Lenovo|Administrator|"
            r"安缇纭|安体云|顾洛谛|蔲蝶晞|缪诗漪|慕星遥|绾碧娥|霍可卿|"
            r"墨雨汐|赫湄辞|欧绯吟|伊漓裳|乔宛杼|甄缃屏|瓯盼泠|霜绮澜|"
            r"姒蕴韶|虞初瑶|柯籁萦|黛思菡|沈绛璃|婕宓凝|晏臻露|歌玥珂|"
            r"瞿芷琪|霂姝窈|阑夜行|台式机|联想本|小米本|家主|老爷)",
            re.IGNORECASE,
        ),
    ),
)

_RE_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_RE_PHONE = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)|(?<!\d)1\d{2}\*{2,}\d{3,4}(?!\d)")
_RE_IPV4 = re.compile(
    r"\b(?:(?:25[0-5]|2[0-4]\d|[01]?\d\d?)\.){3}(?:25[0-5]|2[0-4]\d|[01]?\d\d?)(?::\d{1,5})?\b"
)
_RE_WIN_PATH = re.compile(r"[A-Za-z]:\\[^\s\])\"'`,;，。；：、]+")
_RE_UNIX_PATH = re.compile(r"(?<!\w)/(?:home|Users|root|opt|var|etc|mnt|tmp)/[^\s\])\"'`,;，。；：、]+")
_RE_SECRET = re.compile(
    r"\b(?:bot)?\d{6,12}:[A-Za-z0-9_-]{18,}\b|"
    r"\b(?:sk|xai)-[A-Za-z0-9_-]{12,}\b|"
    r"\bgh[pousr]_[A-Za-z0-9]{12,}\b|"
    r"\bAIza[A-Za-z0-9_-]{16,}\b|"
    r"Bearer\s+[A-Za-z0-9._-]+"
)
_RE_AT_HANDLE = re.compile(r"@[A-Za-z0-9_.-]{2,}")
_RE_URL_QUERY = re.compile(r"(https?://[^\s?]+)\?[^\s)\"']+")
_RE_KEY_KV = re.compile(r"(?i)(password|secret|token|api[_-]?key|cookie)\s*[:=]\s*[^\s,;\"']+")
_RE_UUID = re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.I)


def detect_role(tags_json: str, content: str) -> str:
    try:
        tags_list = json.loads(tags_json or "[]")
        if isinstance(tags_list, list):
            agent_tags = [str(t).lower() for t in tags_list if isinstance(t, str) and t.lower().startswith("agent:")]
            for at in agent_tags:
                for needle, role in ROLE_MAP:
                    if needle.lower() in at:
                        return role
    except Exception:
        pass
    low_tags = (tags_json or "").lower()
    for needle, role in ROLE_MAP:
        if needle.lower() in low_tags:
            return role
    head = (content or "")[:80].lower()
    for needle, role in ROLE_MAP:
        if needle.lower() in head:
            return role
    return "Cluster Agent"


def sanitize_text(raw: str) -> str:
    txt = (raw or "").replace("\r", " ")
    # Collapse excess whitespace while keeping compact structure
    txt = re.sub(r"\s+", " ", txt).strip()
    txt = _RE_EMAIL.sub("[email]", txt)
    txt = _RE_PHONE.sub("[phone]", txt)
    txt = _RE_SECRET.sub("[redacted]", txt)
    txt = _RE_KEY_KV.sub(r"\1=[redacted]", txt)
    txt = _RE_URL_QUERY.sub(r"\1", txt)
    txt = _RE_WIN_PATH.sub("[path]", txt)
    txt = _RE_UNIX_PATH.sub("[path]", txt)
    txt = _RE_IPV4.sub("[host]", txt)
    txt = _RE_UUID.sub("[id]", txt)
    for old, new in TEXT_REPLACEMENTS:
        txt = txt.replace(old, new)
    # Remove any leftover @handles after URLs/emails are gone
    txt = _RE_AT_HANDLE.sub("member", txt)
    # Final ASCII case-insensitive cleanup for leftover operator/host tags (even when joined by _)
    txt = re.sub(r"(?i)(?:ethan\w*|lenovo|piodear|nyxtrek\w*|administrator|bo2bot)", "operator", txt)
    # Strip leftover C:\ or D:\ bare drive prefixes if any punctuation glued them
    txt = re.sub(r"(?i)\b[A-Z]:\\", "[path]/", txt)
    return re.sub(r"\s+", " ", txt).strip()


def format_entry(created_at: str, role: str, ctype: str, content: str, max_len: int = 165) -> str:
    date_part = created_at[:10] if len(created_at) >= 10 else "unknown"
    cleaned = sanitize_text(content)
    # Strip leading bracket header like 【...】 if redundant, keep meaningful summary
    cleaned = re.sub(r"^【[^】]{1,40}】\s*", "", cleaned).strip()
    if len(cleaned) > max_len:
        cleaned = cleaned[: max_len - 3].rstrip() + "..."
    return f"[{date_part} | {role} | {ctype}] {cleaned}"


def audit_clean(text: str) -> List[Tuple[str, int, str]]:
    findings: List[Tuple[str, int, str]] = []
    for lineno, line in enumerate(text.splitlines(), 1):
        for label, rx in AUDIT_PATTERNS:
            for m in rx.finditer(line):
                findings.append((label, lineno, m.group(0)))
    return findings


def build_ledger(
    db_path: str = DEFAULT_DB_PATH,
    target_count: int = 580,
    extra_entries: List[str] | None = None,
) -> Tuple[str, Dict[str, object]]:
    uri = f"file:{os.path.abspath(db_path)}?mode=ro"
    con = sqlite3.connect(uri, uri=True)
    try:
        cur = con.cursor()
        cur.execute(
            """
            SELECT id, created_at, type, tags, content
            FROM contexts
            WHERE created_at LIKE '202%'
              AND length(content) >= 25
            ORDER BY created_at ASC
            """
        )
        rows = cur.fetchall()
    finally:
        con.close()

    filtered: List[Tuple[str, str, str, str]] = []
    for cid, created_at, ctype, tags, content in rows:
        if cid.startswith("58059549"):
            continue
        low = (tags or "").lower() + " " + (content or "")[:80].lower()
        if "dispatch-probe" in low or "verify_probe" in low:
            continue
        if "synthetic" in low and "orchid-17" in (content or "").lower():
            continue
        filtered.append((created_at, ctype, tags or "[]", content))

    if not filtered:
        raise RuntimeError("No valid ISO rows found in bridge.db")

    # Stratified chronological sampling: always include first 4 and last 8, sample evenly across middle
    total_avail = len(filtered)
    n_want = min(target_count, total_avail)
    selected_idx: List[int] = []
    if n_want >= total_avail:
        selected_idx = list(range(total_avail))
    else:
        head_keep = list(range(0, min(4, total_avail)))
        tail_start = max(len(head_keep), total_avail - 8)
        tail_keep = list(range(tail_start, total_avail))
        mid_indices = list(range(len(head_keep), tail_start))
        mid_need = max(0, n_want - len(head_keep) - len(tail_keep))
        if mid_need > 0 and mid_indices:
            step = len(mid_indices) / mid_need
            mid_pick = [mid_indices[int(i * step)] for i in range(mid_need)]
        else:
            mid_pick = []
        selected_idx = sorted(set(head_keep + mid_pick + tail_keep))

    entries: List[str] = []
    first_date = filtered[selected_idx[0]][0][:10]
    last_date = filtered[selected_idx[-1]][0][:10]

    for idx in selected_idx:
        created_at, ctype, tags, content = filtered[idx]
        role = detect_role(tags, content)
        entries.append(format_entry(created_at, role, ctype, content))

    if extra_entries:
        for raw_line in extra_entries:
            entries.append(raw_line.strip())
            m = re.match(r"^\[(\d{4}-\d{2}-\d{2})\s*\|", raw_line.strip())
            if m and m.group(1) > last_date:
                last_date = m.group(1)

    body_text = "\n".join(entries) + "\n"
    # Two-pass header so char count is exact
    def make_header(total_chars: int) -> str:
        return (
            "# GROKHELM REAL SANITIZED MULTI-AGENT CLUSTER LEDGER (NON-SYNTHETIC)\n"
            f"# Source: Real multi-agent coordination SQLite ledger ({total_avail} total historical cards sampled chronologically)\n"
            f"# Coverage: {first_date} to {last_date} | Entries: {len(entries)} | Approximate Total Chars: {total_chars}\n"
            "# Anonymization: All personal names, emails, phone numbers, IPs, host paths, UUIDs, secrets, and handles removed;\n"
            "#   internal agent codenames normalized strictly to product roles (Grok Build CLI, Claude Code, Codex CLI, Antigravity CLI, etc.).\n"
            "# Usage: Read chronologically head-to-tail in one single pass via SubQ Savant (/savant); never split or chunked.\n\n"
        )

    hdr0 = make_header(len(body_text))
    final_hdr = make_header(len(hdr0) + len(body_text))
    full_text = final_hdr + body_text

    findings = audit_clean(full_text)
    if findings:
        preview = "; ".join(f"{lbl}@L{ln}:{val[:20]}" for lbl, ln, val in findings[:8])
        raise RuntimeError(f"Privacy audit FAILED ({len(findings)} hits): {preview}")

    meta = {
        "source_total_rows": total_avail,
        "entries": len(entries),
        "chars": len(full_text),
        "bytes_utf8": len(full_text.encode("utf-8")),
        "first_date": first_date,
        "last_date": last_date,
        "audit_hits": 0,
    }
    return full_text, meta


def main() -> int:
    parser = argparse.ArgumentParser(description="Export real sanitized cluster ledger for GrokHelm /savant.")
    parser.add_argument("--db", default=DEFAULT_DB_PATH, help="Path to bridge.db")
    parser.add_argument("--out", default=DEFAULT_OUT_PATH, help="Output ledger file")
    parser.add_argument("--count", type=int, default=520, help="Target sampled entries (400-800)")
    args = parser.parse_args()

    text, meta = build_ledger(db_path=args.db, target_count=args.count)
    with open(args.out, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    print(json.dumps({"out": args.out, **meta}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
