"""Grok Build CLI adapter (flagship Grok-First backend)."""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

from grokhelm.backends.base import (
    BackendResult,
    BaseBackend,
    StreamEvent,
    extract_text_from_obj,
    parse_all_json_lines,
    parse_last_json,
    pick_str,
)


def _format_prompt_with_attachments(
    prompt: str, attachments: Optional[Dict[str, List[str]]]
) -> str:
    if not attachments:
        return prompt
    lines = [prompt, "", "[Attached local files for inspection]"]
    for img in attachments.get("images", []):
        lines.append(f"- Image: {img}")
    for doc in attachments.get("documents", []):
        lines.append(f"- File: {doc}")
    return "\n".join(lines)


def _extract_stream_events(obj: Dict[str, Any]) -> List[StreamEvent]:
    events: List[StreamEvent] = []
    etype = obj.get("type")
    sid = pick_str(obj, ("session_id", "sessionId"))

    if etype == "system" and obj.get("subtype") == "init":
        events.append(StreamEvent(kind="init", session_id=sid))
        return events

    if etype == "assistant":
        msg = obj.get("message") or {}
        content = msg.get("content") if isinstance(msg, dict) else None
        if isinstance(content, list):
            for block in content:
                if not isinstance(block, dict):
                    continue
                btype = block.get("type")
                if btype == "thinking":
                    events.append(
                        StreamEvent(kind="thinking", text=str(block.get("thinking") or ""), session_id=sid)
                    )
                elif btype == "tool_use":
                    events.append(
                        StreamEvent(
                            kind="tool",
                            tool_name=str(block.get("name") or "tool"),
                            session_id=sid,
                        )
                    )
                elif btype == "text":
                    txt = str(block.get("text") or "")
                    if txt:
                        events.append(StreamEvent(kind="delta", text=txt, session_id=sid))
        return events

    if etype == "result":
        if obj.get("is_error"):
            events.append(
                StreamEvent(
                    kind="error",
                    text=str(obj.get("result") or obj.get("message") or "error"),
                    session_id=sid,
                )
            )
        else:
            txt = extract_text_from_obj(obj) or ""
            events.append(StreamEvent(kind="result", text=txt, session_id=sid))
        return events

    if etype == "thinking":
        txt = str(obj.get("text") or obj.get("thinking") or "")
        if txt:
            events.append(StreamEvent(kind="thinking", text=txt, session_id=sid))
        return events

    if etype == "retry":
        raw_attempt = obj.get("attempt", "?")
        try:
            attempt_num = int(raw_attempt)
        except (TypeError, ValueError):
            attempt_num = 0
        label = (
            f"retry #{attempt_num} (upstream busy — tap 🛑 or switch engine)"
            if attempt_num >= 3
            else f"retry attempt {raw_attempt}"
        )
        events.append(
            StreamEvent(
                kind="tool",
                tool_name=label,
                session_id=sid,
            )
        )
        return events

    if etype == "error":
        events.append(
            StreamEvent(kind="error", text=str(obj.get("message") or "error"), session_id=sid)
        )
    return events


class GrokBackend(BaseBackend):
    """Adapter for xAI Grok Build CLI (`grok`)."""

    name = "grok"
    display_name = "Grok Build CLI"

    def __init__(self, config: Optional[Dict[str, Any]] = None) -> None:
        super().__init__(config)
        self.max_turns: int = int(self.config.get("max_turns", 5))
        self.always_approve: bool = bool(self.config.get("always_approve", True))

    def build_args(
        self,
        prompt: str,
        session_id: Optional[str] = None,
        overrides: Optional[Dict[str, Any]] = None,
        attachments: Optional[Dict[str, List[str]]] = None,
        read_only: bool = False,
    ) -> List[str]:
        ov = overrides or {}
        final_prompt = _format_prompt_with_attachments(prompt, attachments)
        fmt = "stream-json" if self.stream else "json"
        args: List[str] = []

        if session_id:
            args.extend(["-r", session_id])
        args.extend(["-p", final_prompt, "--output-format", fmt])

        if read_only:
            args.extend(["--permission-mode", "plan", "--sandbox", "enabled"])
        else:
            mode = ov.get("mode") or self.default_mode
            if mode:
                args.extend(["--permission-mode", str(mode)])
            elif self.always_approve:
                args.append("--always-approve")

        max_turns = ov.get("max_turns") if ov.get("max_turns") is not None else self.max_turns
        if int(max_turns or 0) > 0:
            args.extend(["--max-turns", str(int(max_turns))])

        model = ov.get("model") or self.default_model
        if model:
            args.extend(["--model", str(model)])

        effort = ov.get("effort") or self.default_effort
        if effort:
            args.extend(["--reasoning-effort", str(effort)])

        cwd = ov.get("cwd") or self.workdir
        if cwd and not self.ssh_target:
            args.extend(["--cwd", str(cwd)])

        for extra_dir in ov.get("add_dirs") or []:
            args.extend(["--add-dir", str(extra_dir)])

        if ov.get("fork_next"):
            args.append("--fork-session")

        if ov.get("worktree"):
            args.extend(["--worktree", str(ov["worktree"])])

        if ov.get("web_search") is False:
            args.append("--disable-web-search")

        if ov.get("memory") is False:
            args.append("--no-memory")

        return args

    def parse_stream_line(self, line: str) -> List[StreamEvent]:
        try:
            obj = json.loads(line)
        except Exception:
            return []
        return _extract_stream_events(obj) if isinstance(obj, dict) else []

    def parse_output(
        self,
        stdout: str,
        stderr: str,
        returncode: int,
        prev_session_id: Optional[str] = None,
    ) -> BackendResult:
        objs = parse_all_json_lines(stdout)
        if not objs and stderr:
            objs = parse_all_json_lines(stderr)
        last = parse_last_json(stdout) or (objs[-1] if objs else None)

        new_sid = prev_session_id
        for obj in reversed(objs):
            sid = pick_str(obj, ("sessionId", "session_id", "session"))
            if sid:
                new_sid = sid
                break

        text: Optional[str] = None
        is_error = returncode != 0
        err_msg: Optional[str] = None
        model: Optional[str] = None
        cost_usd: Optional[float] = None
        in_tok = 0
        out_tok = 0
        cache_tok = 0
        reason_tok = 0

        # Collect assistant delta texts in case result omits text
        assistant_texts: List[str] = []
        for obj in objs:
            if obj.get("type") == "system" and obj.get("model"):
                model = str(obj["model"])
            elif obj.get("type") == "assistant":
                t = extract_text_from_obj(obj)
                if t:
                    assistant_texts.append(t)
            elif obj.get("type") == "error" or obj.get("is_error") is True:
                is_error = True
                err_msg = pick_str(obj, ("message", "error", "detail", "result"))

        if isinstance(last, dict):
            if last.get("type") == "error" or last.get("is_error") is True:
                is_error = True
                err_msg = err_msg or pick_str(last, ("message", "error", "detail", "result"))
            else:
                text = extract_text_from_obj(last)

            if isinstance(last.get("total_cost_usd"), (int, float)):
                cost_usd = float(last["total_cost_usd"])
            usage = last.get("usage")
            if isinstance(usage, dict):
                in_tok = int(usage.get("input_tokens") or usage.get("inputTokens") or 0)
                out_tok = int(usage.get("output_tokens") or usage.get("outputTokens") or 0)
                cache_tok = int(usage.get("cache_read_input_tokens") or usage.get("cacheReadTokens") or 0)
                reason_tok = int(usage.get("reasoning_tokens") or usage.get("reasoningTokens") or 0)
            mu = last.get("modelUsage")
            if isinstance(mu, dict) and mu and not model:
                model = next(iter(mu.keys()))

        if not text and assistant_texts:
            text = "\n\n".join(assistant_texts)

        if is_error:
            detail = err_msg or stderr.strip() or text or stdout.strip() or f"exit={returncode}"
            low = detail.lower()
            if "usage limit" in low or "supergrok" in low:
                detail = f"{detail}\n(提示：当前节点免费 Grok 额度已达上限，可切换其它引擎、配置 XAI_API_KEY 或使用已登录节点)"
            elif "retry_deadline" in low or "did not answer within" in low or "503" in low:
                detail = f"{detail}\n(提示：xAI 上游 503/重试超时，建议检查 x.ai 代理路由或切换其它引擎)"
            return BackendResult(
                text=f"❌ Grok CLI error: {detail}",
                session_id=new_sid,
                is_error=True,
                error_message=detail,
                exit_code=returncode,
                backend_name=self.name,
                model=model,
            )

        return BackendResult(
            text=text or stdout.strip() or stderr.strip() or "(empty)",
            session_id=new_sid,
            is_error=False,
            exit_code=returncode,
            backend_name=self.name,
            model=model,
            cost_usd=cost_usd,
            input_tokens=in_tok,
            output_tokens=out_tok,
            cache_read_tokens=cache_tok,
            reasoning_tokens=reason_tok,
        )

    def list_models(self) -> tuple[int, str]:
        return self.run_aux_command(["models"])

    def get_usage(self) -> tuple[int, str]:
        return self.run_aux_command(["usage"])

    def list_sessions(self) -> tuple[int, str]:
        return self.run_aux_command(["sessions"])

    def doctor(self) -> tuple[int, str]:
        return self.run_aux_command(["doctor"])
