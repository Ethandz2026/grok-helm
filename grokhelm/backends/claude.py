"""Claude Code CLI adapter with stream-json + --verbose support."""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional
import uuid

from grokhelm.backends.base import (
    BackendResult,
    BaseBackend,
    StreamEvent,
    extract_text_from_obj,
    parse_all_json_lines,
    parse_last_json,
    pick_str,
)
from grokhelm.backends.grok import _extract_stream_events, _format_prompt_with_attachments


class ClaudeBackend(BaseBackend):
    """Adapter for Anthropic Claude Code CLI (`claude`)."""

    name = "claude"
    display_name = "Claude Code"

    def __init__(self, config: Optional[Dict[str, Any]] = None) -> None:
        super().__init__(config)
        self.max_turns: int = int(self.config.get("max_turns", 0))

    def prepare_session_id(self, current_session_id: Optional[str]) -> str:
        return current_session_id or str(uuid.uuid4())

    def prepare_invocation(
        self,
        prompt: str,
        session_id: Optional[str] = None,
        overrides: Optional[Dict[str, Any]] = None,
        attachments: Optional[Dict[str, List[str]]] = None,
        read_only: bool = False,
    ) -> tuple[Optional[str], List[str], Optional[str]]:
        is_resume = bool(session_id)
        eff_sid = self.prepare_session_id(session_id)
        eff_cwd = (overrides or {}).get("cwd") or self.workdir
        args = self._build_args_internal(
            prompt=prompt,
            session_id=eff_sid,
            is_resume=is_resume,
            overrides=overrides,
            attachments=attachments,
            read_only=read_only,
        )
        inner = list(self.command_prefix) + [self.command] + args + list(self.extra_args)
        return eff_sid, self._wrap_command(inner, eff_cwd), eff_cwd

    def build_args(
        self,
        prompt: str,
        session_id: Optional[str] = None,
        overrides: Optional[Dict[str, Any]] = None,
        attachments: Optional[Dict[str, List[str]]] = None,
        read_only: bool = False,
    ) -> List[str]:
        return self._build_args_internal(
            prompt=prompt,
            session_id=session_id or str(uuid.uuid4()),
            is_resume=bool(session_id),
            overrides=overrides,
            attachments=attachments,
            read_only=read_only,
        )

    def _build_args_internal(
        self,
        prompt: str,
        session_id: str,
        is_resume: bool,
        overrides: Optional[Dict[str, Any]] = None,
        attachments: Optional[Dict[str, List[str]]] = None,
        read_only: bool = False,
    ) -> List[str]:
        ov = overrides or {}
        final_prompt = _format_prompt_with_attachments(prompt, attachments)
        args: List[str] = ["-p", final_prompt]
        if self.stream:
            # Claude Code requires --verbose when combining --print and --output-format stream-json
            args.extend(["--output-format", "stream-json", "--verbose"])
        else:
            args.extend(["--output-format", "json"])

        if is_resume:
            args.extend(["--resume", session_id])
        else:
            args.extend(["--session-id", session_id])

        if ov.get("fork_next"):
            args.append("--fork-session")

        if read_only:
            args.extend(["--permission-mode", "plan"])
        else:
            mode = ov.get("mode") or self.default_mode
            if mode:
                args.extend(["--permission-mode", str(mode)])

        model = ov.get("model") or self.default_model
        if model:
            args.extend(["--model", str(model)])

        effort = ov.get("effort") or self.default_effort
        if effort:
            args.extend(["--effort", str(effort)])

        if ov.get("fallback_model"):
            args.extend(["--fallback-model", str(ov["fallback_model"])])

        if ov.get("budget_usd") is not None:
            args.extend(["--max-budget-usd", str(ov["budget_usd"])])

        for extra_dir in ov.get("add_dirs") or []:
            args.extend(["--add-dir", str(extra_dir)])

        if ov.get("worktree"):
            args.extend(["--worktree", str(ov["worktree"])])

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
            sid = pick_str(obj, ("session_id", "sessionId", "session"))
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
        assistant_texts: List[str] = []

        for obj in objs:
            if obj.get("type") == "assistant":
                msg = obj.get("message") or {}
                if isinstance(msg, dict) and msg.get("model"):
                    model = str(msg["model"])
                t = extract_text_from_obj(obj)
                if t:
                    assistant_texts.append(t)
            elif obj.get("is_error") is True or obj.get("type") == "error":
                is_error = True
                err_msg = extract_text_from_obj(obj) or pick_str(obj, ("error", "detail", "subtype"))

        if isinstance(last, dict):
            if last.get("is_error") is True or last.get("type") == "error":
                is_error = True
                err_msg = err_msg or extract_text_from_obj(last) or pick_str(last, ("error", "detail"))
            else:
                text = extract_text_from_obj(last)

            if isinstance(last.get("total_cost_usd"), (int, float)):
                cost_usd = float(last["total_cost_usd"])
            usage = last.get("usage")
            if isinstance(usage, dict):
                in_tok = int(usage.get("input_tokens") or 0)
                out_tok = int(usage.get("output_tokens") or 0)
                cache_tok = int(usage.get("cache_read_input_tokens") or 0)
            mu = last.get("modelUsage")
            if isinstance(mu, dict) and mu:
                model = next(iter(mu.keys()))

        if not text and assistant_texts:
            text = "\n\n".join(assistant_texts)

        if is_error:
            detail = err_msg or stderr.strip() or text or stdout.strip() or f"exit={returncode}"
            return BackendResult(
                text=f"❌ Claude Code error: {detail}",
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
        )

    def handback_command(self, session_id: Optional[str], cwd: Optional[str] = None) -> str:
        if not session_id:
            return ""
        return f"claude --resume {session_id}"

    def doctor(self) -> tuple[int, str]:
        return self.run_aux_command(["doctor"])
