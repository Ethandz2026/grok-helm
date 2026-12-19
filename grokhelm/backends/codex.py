"""OpenAI Codex CLI adapter (`codex exec --json` / `codex exec resume`)."""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

from grokhelm.backends.base import (
    BackendResult,
    BaseBackend,
    StreamEvent,
    parse_all_json_lines,
    pick_str,
)


CODEX_SANDBOX_MAP = {
    "plan": "read-only",
    "read-only": "read-only",
    "acceptEdits": "workspace-write",
    "auto": "workspace-write",
    "workspace-write": "workspace-write",
    "dontAsk": "workspace-write",
    "bypassPermissions": "danger-full-access",
    "danger-full-access": "danger-full-access",
}


class CodexBackend(BaseBackend):
    """Adapter for OpenAI Codex CLI (`codex exec`)."""

    name = "codex"
    display_name = "Codex CLI"

    def __init__(self, config: Optional[Dict[str, Any]] = None) -> None:
        super().__init__(config)
        self.disable_mcps: List[str] = [
            str(m).strip() for m in (self.config.get("disable_mcps") or []) if str(m).strip()
        ]
        self.approval_policy: Optional[str] = (
            self.config.get("approval_policy", "never")
        )

    def _common_config_flags(self, effort: Optional[str]) -> List[str]:
        flags: List[str] = []
        if self.approval_policy:
            flags.extend(["-c", f'approval_policy="{self.approval_policy}"'])
        for mcp_name in self.disable_mcps:
            flags.extend(["-c", f"mcp_servers.{mcp_name}.enabled=false"])
        if effort:
            flags.extend(["-c", f'model_reasoning_effort="{effort}"'])
        return flags

    def build_args(
        self,
        prompt: str,
        session_id: Optional[str] = None,
        overrides: Optional[Dict[str, Any]] = None,
        attachments: Optional[Dict[str, List[str]]] = None,
        read_only: bool = False,
    ) -> List[str]:
        ov = overrides or {}
        docs = (attachments or {}).get("documents") or []
        images = (attachments or {}).get("images") or []
        final_prompt = prompt
        if docs:
            final_prompt = (
                prompt
                + "\n\n[Attached local files]\n"
                + "\n".join(f"- File: {d}" for d in docs)
            )

        model = ov.get("model") or self.default_model
        effort = ov.get("effort") or self.default_effort
        raw_mode = ov.get("mode") or self.default_mode
        sandbox_mode = "read-only" if read_only else CODEX_SANDBOX_MAP.get(str(raw_mode or ""), "workspace-write")

        if session_id:
            args: List[str] = ["exec", "resume", "--json", "--skip-git-repo-check"]
            if read_only:
                args.extend(["-c", 'sandbox_mode="read-only"'])
            elif sandbox_mode == "danger-full-access":
                args.append("--dangerously-bypass-approvals-and-sandbox")
            if model:
                args.extend(["-m", str(model)])
            args.extend(self._common_config_flags(effort))
            if ov.get("worktree"):
                args.append("--worktree")
            for img in images:
                args.extend(["-i", img])
            args.extend([session_id, final_prompt])
            return args

        args = ["exec", "--json", "--skip-git-repo-check"]
        if sandbox_mode == "danger-full-access" and not read_only:
            args.append("--dangerously-bypass-approvals-and-sandbox")
        else:
            args.extend(["-s", sandbox_mode])
        if model:
            args.extend(["-m", str(model)])
        args.extend(self._common_config_flags(effort))
        cwd = ov.get("cwd") or self.workdir
        if cwd and not self.ssh_target:
            args.extend(["-C", str(cwd)])
        for extra_dir in ov.get("add_dirs") or []:
            args.extend(["--add-dir", str(extra_dir)])
        if ov.get("worktree"):
            args.append("--worktree")
        for img in images:
            args.extend(["-i", img])
        args.append(final_prompt)
        return args

    def parse_stream_line(self, line: str) -> List[StreamEvent]:
        try:
            obj = json.loads(line)
        except Exception:
            return []
        if not isinstance(obj, dict):
            return []

        etype = obj.get("type")
        if etype == "thread.started":
            tid = pick_str(obj, ("thread_id", "session_id"))
            return [StreamEvent(kind="init", session_id=tid)]

        if etype == "item.completed":
            item = obj.get("item")
            if not isinstance(item, dict):
                return []
            itype = item.get("type")
            if itype == "reasoning":
                return [StreamEvent(kind="thinking", text=str(item.get("text") or ""))]
            if itype == "command_execution":
                cmd = str(item.get("command") or "shell")
                return [StreamEvent(kind="tool", tool_name=f"shell: {cmd[:48]}")]
            if itype == "file_change":
                return [StreamEvent(kind="tool", tool_name="file_change")]
            if itype == "mcp_tool_call":
                return [StreamEvent(kind="tool", tool_name=str(item.get("tool") or "mcp"))]
            if itype == "agent_message":
                return [StreamEvent(kind="delta", text=str(item.get("text") or ""))]

        if etype == "error":
            return [StreamEvent(kind="error", text=str(obj.get("message") or "error"))]
        return []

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

        new_sid = prev_session_id
        messages: List[str] = []
        errors: List[str] = []
        in_tok = 0
        out_tok = 0
        cache_tok = 0
        model: Optional[str] = self.default_model

        for obj in objs:
            etype = obj.get("type")
            if etype == "thread.started":
                tid = pick_str(obj, ("thread_id", "session_id"))
                if tid:
                    new_sid = tid
            elif etype == "item.completed":
                item = obj.get("item")
                if isinstance(item, dict) and item.get("type") == "agent_message":
                    txt = item.get("text")
                    if isinstance(txt, str) and txt.strip():
                        messages.append(txt.strip())
            elif etype == "turn.completed":
                usage = obj.get("usage")
                if isinstance(usage, dict):
                    in_tok += int(usage.get("input_tokens") or 0)
                    out_tok += int(usage.get("output_tokens") or 0)
                    cache_tok += int(usage.get("cached_input_tokens") or 0)
            elif etype == "error" or etype == "turn.failed":
                msg = pick_str(obj, ("message", "error")) or (
                    pick_str(obj.get("error") or {}, ("message",))
                    if isinstance(obj.get("error"), dict)
                    else None
                )
                if msg:
                    errors.append(msg)

        if returncode != 0 or (errors and not messages):
            detail = "; ".join(errors) or stderr.strip() or stdout.strip() or f"exit={returncode}"
            return BackendResult(
                text=f"❌ Codex CLI error: {detail}",
                session_id=new_sid,
                is_error=True,
                error_message=detail,
                exit_code=returncode,
                backend_name=self.name,
                model=model,
            )

        body = "\n\n".join(messages) if messages else (stdout.strip() or stderr.strip() or "(empty)")
        return BackendResult(
            text=body,
            session_id=new_sid,
            is_error=False,
            exit_code=returncode,
            backend_name=self.name,
            model=model,
            input_tokens=in_tok,
            output_tokens=out_tok,
            cache_read_tokens=cache_tok,
        )

    def handback_command(self, session_id: Optional[str], cwd: Optional[str] = None) -> str:
        if not session_id:
            return ""
        return f"codex exec resume {session_id}"
