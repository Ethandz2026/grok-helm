"""Savant long-context backend for GrokHelm (SubQ ContextMax via OpenCode CLI).

Core idea: GrokHelm routes tasks to four agents from one Telegram chat.
The /savant command collects the sanitized ledger of all four agents plus
the chronological cluster task history (`savant_history.txt`) and asks SubQ
Savant to read the *entire* file in a single pass -- no retrieval, no
chunking -- then return a global progress summary and dispatch recommendation.

Transport: OpenCode CLI free lane `opencode/subq-savant-1.4-free`.
Important: `stdin=subprocess.DEVNULL` is mandatory; leaving stdin open causes
`opencode run` to hang silently in non-interactive mode and swallow HTTP 429
errors.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


MODEL = "opencode/subq-savant-1.4-free"
DEFAULT_SAVANT_TIMEOUT_S = 900

PROMPT = (
    "You are the long-context coordinator for a multi-agent cluster. "
    "The attached file is the cluster's complete sanitized coordination ledger: "
    "thousands of full-text entries spanning about three months. "
    "Read it head to tail in ONE pass, no sampling. Reply in English with a "
    "global audit: (1) where each agent currently stands, "
    "(2) promises or tasks still unfulfilled and who owns them, "
    "(3) decisions that were later reversed, with both versions and dates, "
    "(4) duplicated or colliding work across agents, "
    "(5) the main blocker now and who should take the next task and why. "
    "Cite specific entry dates from the beginning, middle, and end of the "
    "ledger to prove the full pass."
)

_RETRY_AFTER_RE = re.compile(
    r"(?i)(?:retryafter|retry_after|retry-after)[\"']?\s*[:=]\s*[\"']?([0-9]+(?:\.[0-9]+)?\s*[smhd]?|\d+)"
)


class SavantRateLimitError(RuntimeError):
    """Raised when the SubQ / OpenCode Savant lane returns HTTP 429 / usage limit."""

    def __init__(self, message: str, retry_after: str = "") -> None:
        super().__init__(message)
        self.retry_after = retry_after


class SavantTimeoutError(RuntimeError):
    """Raised when a single Savant pass exceeds timeout_s."""


def _is_rate_limit_text(text: str) -> bool:
    low = (text or "").lower()
    return any(
        marker in low
        for marker in ("429", "rate limit", "rate_limit", "usage limit", "retryafter", "quota exceeded")
    )


def _extract_retry_after(text: str) -> str:
    m = _RETRY_AFTER_RE.search(text or "")
    return m.group(1).strip() if m else ""


def _parse_opencode_json_lines(raw_stdout: str) -> Tuple[str, Dict[str, Any], List[str]]:
    parts: List[str] = []
    errors: List[str] = []
    meta: Dict[str, Any] = {}
    for line in (raw_stdout or "").splitlines():
        s = line.strip()
        if not s.startswith("{"):
            continue
        try:
            event = json.loads(s)
        except json.JSONDecodeError:
            continue
        if not isinstance(event, dict):
            continue
        if event.get("type") == "error" or event.get("error"):
            err_obj = event.get("error") or event.get("message") or s
            errors.append(json.dumps(err_obj, ensure_ascii=False) if isinstance(err_obj, dict) else str(err_obj))
        part = event.get("part") or {}
        if isinstance(part, dict):
            if part.get("type") == "text" and part.get("text"):
                parts.append(str(part["text"]))
            tokens = part.get("tokens")
            if isinstance(tokens, dict):
                meta["input_tokens"] = int(tokens.get("input") or tokens.get("input_tokens") or meta.get("input_tokens") or 0)
                meta["output_tokens"] = int(tokens.get("output") or tokens.get("output_tokens") or meta.get("output_tokens") or 0)
        usage = event.get("usage")
        if isinstance(usage, dict):
            meta["input_tokens"] = int(usage.get("input_tokens") or usage.get("input") or meta.get("input_tokens") or 0)
            meta["output_tokens"] = int(usage.get("output_tokens") or usage.get("output") or meta.get("output_tokens") or 0)
    return "\n".join(parts).strip(), meta, errors


def summarize_history_detailed(
    history_text: str, timeout_s: int = DEFAULT_SAVANT_TIMEOUT_S
) -> Tuple[str, Dict[str, Any]]:
    """Send the full sanitized history to Savant in one pass and return (text, metrics)."""
    t0 = time.monotonic()
    with tempfile.NamedTemporaryFile(
        "w", suffix=".txt", delete=False, encoding="utf-8"
    ) as fh:
        fh.write(history_text)
        history_path = fh.name

    try:
        # On Windows opencode may be an npm .CMD shim; CreateProcess skips PATHEXT.
        opencode_exe = shutil.which("opencode") or "opencode"
        cmd = [
            opencode_exe,
            "run",
            "--standalone",
            "--auto",
            "--format",
            "json",
            "-m",
            MODEL,
            "-f",
            history_path,
            PROMPT,
        ]
        if opencode_exe.lower().endswith((".cmd", ".bat")):
            cmd = ["cmd.exe", "/c"] + cmd

        try:
            proc = subprocess.run(
                cmd,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout_s,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except subprocess.TimeoutExpired as exc:
            raise SavantTimeoutError(
                f"Savant timed out after {timeout_s}s"
            ) from exc
    finally:
        Path(history_path).unlink(missing_ok=True)

    elapsed_s = round(time.monotonic() - t0, 1)
    combined = "\n".join(x for x in (proc.stdout, proc.stderr) if x)
    text_out, meta, json_errors = _parse_opencode_json_lines(proc.stdout or "")
    meta["elapsed_s"] = elapsed_s
    meta["chars"] = len(history_text)
    meta["model"] = MODEL

    if proc.returncode != 0 or (json_errors and not text_out):
        detail = "\n".join(json_errors) if json_errors else (proc.stderr or proc.stdout or "")
        detail_tail = detail.strip()[-600:]
        if _is_rate_limit_text(combined):
            retry_after = _extract_retry_after(combined)
            raise SavantRateLimitError(
                f"Savant rate limited (429): {detail_tail}",
                retry_after=retry_after,
            )
        raise RuntimeError(
            f"Savant call failed (exit {proc.returncode}): {detail_tail}"
        )

    final_text = text_out or (proc.stdout or "").strip()
    if not final_text and _is_rate_limit_text(combined):
        raise SavantRateLimitError(
            f"Savant rate limited (429): {combined[-400:]}",
            retry_after=_extract_retry_after(combined),
        )
    return final_text, meta


def summarize_history(
    history_text: str, timeout_s: int = DEFAULT_SAVANT_TIMEOUT_S
) -> str:
    """Backward-compatible wrapper returning only the summary text."""
    text, _ = summarize_history_detailed(history_text, timeout_s=timeout_s)
    return text
