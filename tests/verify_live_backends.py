#!/usr/bin/env python3
"""Live multi-backend verification script for GrokHelm (Grok, Claude, Codex, Antigravity)."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import uuid

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from grokhelm.backends import (
    AntigravityBackend,
    ClaudeBackend,
    CodexBackend,
    GrokBackend,
)


def _find_cmd(preferred: str, fallbacks: list[str]) -> str | None:
    if shutil.which(preferred):
        return preferred
    for cand in fallbacks:
        exp = os.path.expanduser(cand)
        if os.path.exists(exp) or shutil.which(exp):
            return exp
    return None


def verify_two_turns(backend, label: str, read_only: bool = False) -> dict:
    marker = f"GH_{label.upper()}_{uuid.uuid4().hex[:5]}"
    r1 = backend.run(
        f"Remember this exact token: {marker}. Reply with only ACK.",
        session_id=None,
        read_only=read_only,
    )
    if r1.is_error or not r1.session_id:
        return {
            "status": "failed",
            "stage": "turn1",
            "error": r1.error_message or r1.text,
            "duration_ms": r1.duration_ms,
        }
    r2 = backend.run(
        "What exact token did I ask you to remember in the previous turn? Reply with only that token.",
        session_id=r1.session_id,
        read_only=read_only,
    )
    if r2.is_error:
        return {
            "status": "failed",
            "stage": "turn2",
            "session_id_1": r1.session_id,
            "error": r2.error_message or r2.text,
            "duration_ms": r2.duration_ms,
        }
    return {
        "status": "passed",
        "marker": marker,
        "session_id_1": r1.session_id,
        "session_id_2": r2.session_id,
        "session_id_unchanged": r1.session_id == r2.session_id,
        "recalled_marker": marker in r2.text,
        "turn1_reply": r1.text[:120],
        "turn2_reply": r2.text[:120],
        "turn1_ms": r1.duration_ms,
        "turn2_ms": r2.duration_ms,
        "cost_usd": (r1.cost_usd or 0.0) + (r2.cost_usd or 0.0),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify GrokHelm live backends")
    parser.add_argument("--remote-grok", default=os.environ.get("HERMES_REMOTE_HOST") or None, help="SSH target for Grok (e.g. user@<tailscale-ip>)")
    parser.add_argument("--remote-codex", default=None, help="SSH target for Codex")
    parser.add_argument("--codex-model", default=None, help="Optional model override for Codex")
    parser.add_argument(
        "--codex-disable-mcps",
        default="",
        help="Comma-separated MCP server names to disable for headless Codex (e.g. node_repl,custom_mcp)",
    )
    parser.add_argument("--include-agy", action="store_true", help="Also attempt Antigravity agy CLI")
    args = parser.parse_args()

    report: dict = {}

    # 1. Grok
    if args.remote_grok:
        gb = GrokBackend({"command": "grok", "ssh_target": args.remote_grok, "timeout_sec": 180, "max_turns": 2, "effort": "low"})
        report["grok"] = verify_two_turns(gb, "grok")
    else:
        gbin = _find_cmd("grok", [r"~\.grok\bin\grok.EXE", r"~\.grok\bin\grok"])
        if gbin:
            gb = GrokBackend({"command": gbin, "timeout_sec": 180, "max_turns": 2, "effort": "low"})
            report["grok"] = verify_two_turns(gb, "grok")
        else:
            report["grok"] = {"status": "skipped", "reason": "grok CLI not found locally"}

    # 2. Claude
    cbin = _find_cmd("claude", [r"~\.local\bin\claude.EXE"])
    if cbin:
        cb = ClaudeBackend({"command": cbin, "timeout_sec": 120})
        report["claude"] = verify_two_turns(cb, "claude")
    else:
        report["claude"] = {"status": "skipped", "reason": "claude CLI not found locally"}

    # 3. Codex
    disable_mcps = [x.strip() for x in args.codex_disable_mcps.split(",") if x.strip()]
    if args.remote_codex:
        cxb = CodexBackend({
            "command": "codex",
            "ssh_target": args.remote_codex,
            "timeout_sec": 120,
            "effort": "low",
            "model": args.codex_model,
            "disable_mcps": disable_mcps,
        })
        report["codex"] = verify_two_turns(cxb, "codex", read_only=True)
    else:
        cxbin = _find_cmd("codex", [r"~\.paseo\codex-latest.cmd", r"~\AppData\Roaming\npm\codex.CMD"])
        if cxbin:
            cxb = CodexBackend({
                "command": cxbin,
                "timeout_sec": 120,
                "effort": "low",
                "model": args.codex_model,
                "disable_mcps": disable_mcps,
            })
            report["codex"] = verify_two_turns(cxb, "codex", read_only=True)
        else:
            report["codex"] = {"status": "skipped", "reason": "codex CLI not found locally"}

    # 4. Antigravity (optional)
    if args.include_agy:
        abin = _find_cmd("agy", [r"~\AppData\Local\agy\bin\agy.EXE"])
        if abin:
            ab = AntigravityBackend({"command": abin, "timeout_sec": 120})
            report["antigravity"] = verify_two_turns(ab, "agy", read_only=True)
        else:
            report["antigravity"] = {"status": "skipped", "reason": "agy CLI not found locally"}
    else:
        report["antigravity"] = {"status": "skipped", "reason": "adapter unit-tested; pass --include-agy to probe live agy"}

    print(json.dumps(report, ensure_ascii=False, indent=2))
    failed = [k for k, v in report.items() if v.get("status") == "failed"]
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
