"""Google Antigravity CLI (`agy`) backend adapter."""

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
from grokhelm.backends.grok import _extract_stream_events, _format_prompt_with_attachments


AGY_MODE_MAP = {
    "plan": "plan",
    "acceptEdits": "accept-edits",
    "accept-edits": "accept-edits",
    "auto": "auto",
}


class AntigravityBackend(BaseBackend):
    """Adapter for Google Antigravity CLI (`agy`)."""

    name = "antigravity"
    display_name = "Antigravity CLI"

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
        args: List[str] = ["-p", final_prompt, "--output-format", fmt]

        if session_id:
            args.extend(["-r", session_id])

        if read_only:
            args.extend(["--mode", "plan", "--sandbox"])
        else:
            raw_mode = ov.get("mode") or self.default_mode
            if raw_mode == "bypassPermissions":
                args.append("--dangerously-skip-permissions")
            elif raw_mode in AGY_MODE_MAP:
                args.extend(["--mode", AGY_MODE_MAP[str(raw_mode)]])

        model = ov.get("model") or self.default_model
        if model:
            args.extend(["--model", str(model)])

        effort = ov.get("effort") or self.default_effort
        if effort:
            args.extend(["--effort", str(effort)])

        for extra_dir in ov.get("add_dirs") or []:
            args.extend(["--add-dir", str(extra_dir)])

        return args

    def parse_stream_line(self, line: str) -> List[StreamEvent]:
        try:
            obj = json.loads(line)
        except Exception:
            return []
        if not isinstance(obj, dict):
            return []

        ev = obj.get("event")
        if ev == "init":
            return [
                StreamEvent(
                    kind="init",
                    session_id=pick_str(obj, ("conversation_id", "session_id", "sessionId")),
                )
            ]

        if ev == "step_update":
            su = obj.get("step_update")
            if not isinstance(su, dict):
                return []
            cid = pick_str(su, ("conversation_id",)) or pick_str(obj, ("conversation_id",))
            stype = su.get("step_type")
            if su.get("text_delta"):
                return [
                    StreamEvent(kind="delta", text=str(su["text_delta"]), session_id=cid)
                ]
            if su.get("thinking_delta") or stype in ("thinking", "planner_thought"):
                return [
                    StreamEvent(
                        kind="thinking",
                        text=str(su.get("thinking_delta") or ""),
                        session_id=cid,
                    )
                ]
            if stype not in ("user_input", "system_message", "agent_response", None):
                return [StreamEvent(kind="tool", tool_name=str(stype), session_id=cid)]
            return []

        if ev == "result":
            res = obj.get("result")
            if isinstance(res, dict):
                cid = pick_str(res, ("conversation_id",)) or pick_str(obj, ("conversation_id",))
                status = res.get("status")
                if status not in (None, "SUCCESS", "OK"):
                    return [
                        StreamEvent(
                            kind="error",
                            text=str(res.get("error") or res.get("message") or res.get("response") or status),
                            session_id=cid,
                        )
                    ]
                return [
                    StreamEvent(
                        kind="result",
                        text=str(res.get("response") or res.get("text") or ""),
                        session_id=cid,
                    )
                ]

        return _extract_stream_events(obj)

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
            sid = pick_str(obj, ("conversation_id", "conversationId", "session_id", "sessionId"))
            if not sid and isinstance(obj.get("result"), dict):
                sid = pick_str(obj["result"], ("conversation_id", "conversationId", "session_id"))
            if not sid and isinstance(obj.get("step_update"), dict):
                sid = pick_str(obj["step_update"], ("conversation_id", "conversationId"))
            if sid:
                new_sid = sid
                break

        text: Optional[str] = None
        is_error = returncode != 0
        err_msg: Optional[str] = None
        model: Optional[str] = self.default_model
        in_tok = 0
        out_tok = 0
        cache_tok = 0
        reason_tok = 0
        delta_chunks: List[str] = []
        assistant_texts: List[str] = []

        for obj in objs:
            ev = obj.get("event")
            if ev == "step_update" and isinstance(obj.get("step_update"), dict):
                su = obj["step_update"]
                if su.get("step_type") == "agent_response" and isinstance(su.get("text_delta"), str):
                    delta_chunks.append(su["text_delta"])
            elif ev == "result" and isinstance(obj.get("result"), dict):
                res = obj["result"]
                status = res.get("status")
                if status not in (None, "SUCCESS", "OK"):
                    is_error = True
                    err_msg = pick_str(res, ("error", "message", "response")) or str(status)
                else:
                    resp = res.get("response") or res.get("text")
                    if isinstance(resp, str) and resp.strip():
                        text = resp.strip()
                usage = res.get("usage")
                if isinstance(usage, dict):
                    in_tok = int(usage.get("input_tokens") or 0)
                    out_tok = int(usage.get("output_tokens") or 0)
                    cache_tok = int(usage.get("cache_read_tokens") or 0)
                    reason_tok = int(usage.get("thinking_tokens") or 0)
            elif obj.get("type") == "assistant":
                t = extract_text_from_obj(obj)
                if t:
                    assistant_texts.append(t)
            elif obj.get("is_error") is True or obj.get("type") == "error":
                is_error = True
                err_msg = extract_text_from_obj(obj) or pick_str(obj, ("message", "error", "detail"))

        if text is None and delta_chunks:
            joined = "".join(delta_chunks).strip()
            if joined:
                text = joined

        if text is None and isinstance(last, dict) and last.get("event") != "result":
            if last.get("is_error") is True or last.get("type") == "error":
                is_error = True
                err_msg = err_msg or extract_text_from_obj(last) or pick_str(last, ("message", "error"))
            else:
                text = extract_text_from_obj(last)
            if isinstance(last.get("model"), str):
                model = last["model"]

        if not text and assistant_texts:
            text = "\n\n".join(assistant_texts)

        if is_error:
            detail = err_msg or stderr.strip() or text or stdout.strip() or f"exit={returncode}"
            return BackendResult(
                text=f"❌ Antigravity CLI error: {detail}",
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
            input_tokens=in_tok,
            output_tokens=out_tok,
            cache_read_tokens=cache_tok,
            reasoning_tokens=reason_tok,
        )

    def list_models(self) -> tuple[int, str]:
        return self.run_aux_command(["models"])

    def handback_command(self, session_id: Optional[str], cwd: Optional[str] = None) -> str:
        if not session_id:
            return ""
        return f"agy --resume {session_id}"
