"""Telegram HTML formatting, fence-aware chunking, and telemetry footers."""

from __future__ import annotations

import html
import re
from typing import TYPE_CHECKING, List, Optional

if TYPE_CHECKING:
    from grokhelm.backends.base import BackendResult


FENCE_RE = re.compile(r"^```([A-Za-z0-9_+-]*)\s*$")
CODE_BLOCK_RE = re.compile(r"```([A-Za-z0-9_+-]*)\n?(.*?)```", re.DOTALL)
INLINE_CODE_RE = re.compile(r"`([^`\n]+)`")
BOLD_RE = re.compile(r"\*\*(.+?)\*\*")


def split_chunks_fence_aware(text: str, chunk_size: int = 3800) -> List[str]:
    """Split long markdown text without dropping content or breaking fenced code blocks."""
    content = (text or "").strip()
    if not content:
        return ["(empty)"]
    if len(content) <= chunk_size:
        return [content]

    chunks: List[str] = []
    remaining = content
    open_fence_lang: Optional[str] = None

    while remaining:
        prefix = f"```{open_fence_lang}\n" if open_fence_lang is not None else ""
        # Reserve room for closing fence ("\n```") in case we split mid-fence
        budget = max(200, chunk_size - len(prefix) - 6)

        if len(remaining) <= budget:
            piece = prefix + remaining
            if open_fence_lang is not None and _track_fence_state(remaining, open_fence_lang) is not None:
                piece += "\n```"
            chunks.append(piece)
            break

        window = remaining[:budget]
        cut = -1
        for sep in ("\n\n", "\n", " "):
            pos = window.rfind(sep)
            if pos >= budget // 3:
                cut = pos + len(sep)
                break
        if cut <= 0:
            cut = budget

        raw_slice = remaining[:cut].rstrip()
        remaining = remaining[cut:].lstrip()

        next_fence = _track_fence_state(raw_slice, open_fence_lang)
        piece = prefix + raw_slice
        if next_fence is not None:
            piece += "\n```"
        chunks.append(piece)
        open_fence_lang = next_fence

    return chunks or ["(empty)"]


def _track_fence_state(segment: str, current_lang: Optional[str]) -> Optional[str]:
    state = current_lang
    for line in segment.splitlines():
        m = FENCE_RE.match(line.strip())
        if m:
            if state is None:
                state = m.group(1) or ""
            else:
                state = None
    return state


def markdown_to_telegram_html(text: str) -> str:
    """Convert subset of Markdown safely to Telegram HTML (only <, >, & escaped)."""
    raw = text or ""
    placeholders: List[str] = []

    def _hold(html_snippet: str) -> str:
        token = f"\x00PH{len(placeholders)}\x00"
        placeholders.append(html_snippet)
        return token

    def _sub_block(match: re.Match[str]) -> str:
        lang = html.escape(match.group(1).strip())
        body = html.escape(match.group(2).strip("\n"))
        if lang:
            return _hold(f'<pre><code class="language-{lang}">{body}</code></pre>')
        return _hold(f"<pre><code>{body}</code></pre>")

    def _sub_inline(match: re.Match[str]) -> str:
        return _hold(f"<code>{html.escape(match.group(1))}</code>")

    def _sub_bold(match: re.Match[str]) -> str:
        return _hold(f"<b>{html.escape(match.group(1))}</b>")

    staged = CODE_BLOCK_RE.sub(_sub_block, raw)
    staged = INLINE_CODE_RE.sub(_sub_inline, staged)
    staged = BOLD_RE.sub(_sub_bold, staged)
    escaped = html.escape(staged)

    for idx, snippet in enumerate(placeholders):
        escaped = escaped.replace(f"\x00PH{idx}\x00", snippet)
    return escaped


def format_telemetry_footer(res: "BackendResult", icon: str = "⚡") -> str:
    """Render concise single-line execution telemetry footer."""
    parts: List[str] = [f"{icon} {res.model or res.backend_name}"]
    if res.duration_ms > 0:
        parts.append(f"{res.duration_ms / 1000:.1f}s")
    total_tok = (res.input_tokens or 0) + (res.output_tokens or 0)
    if total_tok > 0:
        if total_tok >= 1000:
            parts.append(f"{total_tok / 1000:.1f}k tok")
        else:
            parts.append(f"{total_tok} tok")
    if res.cost_usd is not None and res.cost_usd > 0:
        parts.append(f"${res.cost_usd:.4f}" if res.cost_usd < 0.01 else f"${res.cost_usd:.2f}")
    return " · ".join(parts)
