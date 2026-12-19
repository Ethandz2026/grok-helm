"""Base adapter, streaming event schema, JSON extraction, and subprocess runner."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
import glob
import json
import os
import shlex
import shutil
import subprocess
import threading
import time
from typing import Any, Callable, Dict, List, Optional


@dataclass
class StreamEvent:
    """Normalized incremental event emitted during CLI execution."""

    kind: str  # init | thinking | tool | delta | result | error
    text: str = ""
    tool_name: str = ""
    session_id: Optional[str] = None


@dataclass
class BackendResult:
    """Normalized execution result returned by any CLI backend."""

    text: str
    session_id: Optional[str] = None
    is_error: bool = False
    error_message: Optional[str] = None
    exit_code: int = 0
    duration_ms: int = 0
    backend_name: str = ""
    model: Optional[str] = None
    cost_usd: Optional[float] = None
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    reasoning_tokens: int = 0
    raw_metadata: Dict[str, Any] = field(default_factory=dict)


def parse_last_json(text: str) -> Optional[Dict[str, Any]]:
    """Scan stdout tolerantly and return the last valid JSON object using raw_decode."""
    if not text:
        return None
    decoder = json.JSONDecoder()
    last: Optional[Dict[str, Any]] = None
    idx = 0
    length = len(text)
    while idx < length:
        start = text.find("{", idx)
        if start < 0:
            break
        try:
            obj, end = decoder.raw_decode(text[start:])
            if isinstance(obj, dict):
                last = obj
                idx = start + end
                continue
        except Exception:
            pass
        idx = start + 1
    return last


def parse_all_json_lines(text: str) -> List[Dict[str, Any]]:
    """Extract all valid JSON objects from mixed JSONL/stdout text."""
    if not text:
        return []
    decoder = json.JSONDecoder()
    items: List[Dict[str, Any]] = []
    idx = 0
    length = len(text)
    while idx < length:
        start = text.find("{", idx)
        if start < 0:
            break
        try:
            obj, end = decoder.raw_decode(text[start:])
            if isinstance(obj, dict):
                items.append(obj)
                idx = start + end
                continue
        except Exception:
            pass
        idx = start + 1
    return items


def pick_str(obj: Optional[Dict[str, Any]], keys: tuple[str, ...]) -> Optional[str]:
    if not isinstance(obj, dict):
        return None
    for k in keys:
        val = obj.get(k)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return None


def extract_text_from_obj(obj: Dict[str, Any]) -> Optional[str]:
    if obj.get("type") == "user":
        return None
    msg_check = obj.get("message")
    if isinstance(msg_check, dict) and msg_check.get("role") == "user":
        return None
    direct = pick_str(obj, ("result", "response", "text", "output", "answer", "content"))
    if direct:
        return direct
    msg = obj.get("message")
    if isinstance(msg, str) and msg.strip():
        return msg.strip()
    if isinstance(msg, dict):
        nested = pick_str(msg, ("text", "content", "result"))
        if nested:
            return nested
        parts = msg.get("content")
        if isinstance(parts, list):
            texts = [
                p.get("text", "")
                for p in parts
                if isinstance(p, dict) and p.get("type", "text") == "text" and isinstance(p.get("text"), str)
            ]
            joined = "\n".join(t for t in texts if t).strip()
            if joined:
                return joined
    return None


class BaseBackend(ABC):
    """Abstract base class for pluggable CLI agent backends."""

    name: str = ""
    display_name: str = ""

    def __init__(self, config: Optional[Dict[str, Any]] = None) -> None:
        self.config: Dict[str, Any] = dict(config or {})
        self.enabled: bool = bool(self.config.get("enabled", True))
        self.command: str = str(self.config.get("command") or self.name)
        self.timeout_sec: int = int(self.config.get("timeout_sec", 300))
        self.workdir: Optional[str] = self.config.get("workdir") or None
        self.default_model: Optional[str] = self.config.get("model") or None
        self.default_effort: Optional[str] = self.config.get("effort") or None
        self.default_mode: Optional[str] = self.config.get("mode") or None
        self.stream: bool = bool(self.config.get("stream", True))
        self.extra_args: List[str] = [str(a) for a in self.config.get("extra_args", [])]
        self.command_prefix: List[str] = [
            str(a) for a in self.config.get("command_prefix", [])
        ]
        self.ssh_target: Optional[str] = self.config.get("ssh_target") or None
        self.ssh_options: List[str] = [
            str(a) for a in self.config.get("ssh_options", ["-n", "-o", "BatchMode=yes"])
        ]

    KNOWN_FALLBACK_GLOBS: Dict[str, tuple[str, ...]] = {
        "grok": ("~/.grok/bin/grok.EXE", "~/.grok/bin/grok"),
        "claude": (
            "~/.local/bin/claude.EXE",
            "~/.local/bin/claude",
            "~/AppData/Local/Claude-3p/claude-code/*/*/claude.exe",
        ),
        "codex": (
            "~/.paseo/codex-latest.cmd",
            "~/AppData/Roaming/npm/codex.CMD",
            r"C:\Program Files\WindowsApps\OpenAI.Codex_*\app\resources\codex.exe",
        ),
        "antigravity": (
            "~/AppData/Local/agy/bin/agy.EXE",
            "~/AppData/Local/agy/bin/agy",
            "~/.local/bin/agy",
        ),
    }

    def resolve_local_command(self) -> Optional[str]:
        if os.path.isabs(self.command):
            return self.command if os.path.exists(self.command) else None
        found = shutil.which(self.command)
        if found:
            return found
        if self.command == self.name or self.command in ("agy", "grok", "claude", "codex"):
            for pattern in self.KNOWN_FALLBACK_GLOBS.get(self.name, ()):
                matches = sorted(glob.glob(os.path.expanduser(pattern)), reverse=True)
                for m in matches:
                    if os.path.isfile(m):
                        return m
        return None

    def is_available(self) -> bool:
        if not self.enabled:
            return False
        if self.ssh_target or self.command_prefix:
            return True
        return self.resolve_local_command() is not None

    def availability_detail(self) -> str:
        if not self.enabled:
            return "disabled"
        if self.ssh_target:
            return f"ssh:{self.ssh_target}"
        if self.command_prefix:
            return "custom-prefix"
        resolved = self.resolve_local_command()
        return resolved if resolved else "cli-not-found"

    def prepare_session_id(self, current_session_id: Optional[str]) -> Optional[str]:
        return current_session_id

    @abstractmethod
    def build_args(
        self,
        prompt: str,
        session_id: Optional[str] = None,
        overrides: Optional[Dict[str, Any]] = None,
        attachments: Optional[Dict[str, List[str]]] = None,
        read_only: bool = False,
    ) -> List[str]:
        """Build CLI arguments (excluding executable/prefix)."""

    def parse_stream_line(self, line: str) -> List[StreamEvent]:
        """Optional incremental JSONL parser; returns normalized StreamEvents."""
        return []

    @abstractmethod
    def parse_output(
        self,
        stdout: str,
        stderr: str,
        returncode: int,
        prev_session_id: Optional[str] = None,
    ) -> BackendResult:
        """Parse full CLI output into a normalized BackendResult."""

    def handback_command(self, session_id: Optional[str], cwd: Optional[str] = None) -> str:
        if not session_id:
            return ""
        return f"{self.command} -r {session_id}"

    def _wrap_command(
        self, inner_cmd: List[str], effective_cwd: Optional[str] = None
    ) -> List[str]:
        if self.ssh_target:
            remote_line = " ".join(shlex.quote(part) for part in inner_cmd)
            if effective_cwd:
                remote_line = f"cd {shlex.quote(effective_cwd)} && {remote_line}"
            return ["ssh", *self.ssh_options, self.ssh_target, remote_line]

        if os.name == "nt" and inner_cmd:
            exe = inner_cmd[0]
            resolved = exe if os.path.isabs(exe) else (self.resolve_local_command() or shutil.which(exe) or exe)
            if resolved.lower().endswith((".cmd", ".bat")):
                return ["cmd", "/c", resolved, *inner_cmd[1:]]
            return [resolved, *inner_cmd[1:]]

        if inner_cmd and not os.path.isabs(inner_cmd[0]):
            resolved_posix = self.resolve_local_command()
            if resolved_posix:
                return [resolved_posix, *inner_cmd[1:]]

        return inner_cmd

    def prepare_invocation(
        self,
        prompt: str,
        session_id: Optional[str] = None,
        overrides: Optional[Dict[str, Any]] = None,
        attachments: Optional[Dict[str, List[str]]] = None,
        read_only: bool = False,
    ) -> tuple[Optional[str], List[str], Optional[str]]:
        eff_sid = self.prepare_session_id(session_id)
        eff_cwd = (overrides or {}).get("cwd") or self.workdir
        args = self.build_args(
            prompt=prompt,
            session_id=eff_sid,
            overrides=overrides,
            attachments=attachments,
            read_only=read_only,
        )
        inner = list(self.command_prefix) + [self.command] + args + list(self.extra_args)
        return eff_sid, self._wrap_command(inner, eff_cwd), eff_cwd

    def run(
        self,
        prompt: str,
        session_id: Optional[str] = None,
        overrides: Optional[Dict[str, Any]] = None,
        attachments: Optional[Dict[str, List[str]]] = None,
        read_only: bool = False,
        on_event: Optional[Callable[[StreamEvent], None]] = None,
        on_process: Optional[Callable[[Optional[subprocess.Popen[str]]], None]] = None,
        timeout: Optional[int] = None,
    ) -> BackendResult:
        """Execute one turn while streaming stdout events and exposing Popen for /stop."""
        eff_sid, cmd, eff_cwd = self.prepare_invocation(
            prompt=prompt,
            session_id=session_id,
            overrides=overrides,
            attachments=attachments,
            read_only=read_only,
        )
        eff_timeout = timeout if timeout is not None else self.timeout_sec
        started = time.monotonic()

        popen_kwargs: Dict[str, Any] = {
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.PIPE,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
        }
        if eff_cwd and not self.ssh_target and os.path.isdir(eff_cwd):
            popen_kwargs["cwd"] = eff_cwd
        if os.name == "nt":
            popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)

        try:
            proc = subprocess.Popen(cmd, **popen_kwargs)
        except FileNotFoundError:
            return BackendResult(
                text=f"Backend `{self.command}` not found in PATH.",
                session_id=session_id,
                is_error=True,
                error_message=f"command not found: {self.command}",
                exit_code=127,
                duration_ms=int((time.monotonic() - started) * 1000),
                backend_name=self.name,
            )
        except Exception as exc:
            return BackendResult(
                text=f"Failed to start `{self.name}`: {exc}",
                session_id=session_id,
                is_error=True,
                error_message=str(exc),
                exit_code=1,
                duration_ms=int((time.monotonic() - started) * 1000),
                backend_name=self.name,
            )

        if on_process:
            on_process(proc)

        stdout_chunks: List[str] = []
        stderr_chunks: List[str] = []

        def _pump_stdout() -> None:
            if proc.stdout is None:
                return
            try:
                for line in iter(proc.stdout.readline, ""):
                    stdout_chunks.append(line)
                    if on_event is not None:
                        try:
                            for evt in self.parse_stream_line(line):
                                on_event(evt)
                        except Exception:
                            pass
            finally:
                try:
                    proc.stdout.close()
                except Exception:
                    pass

        def _pump_stderr() -> None:
            if proc.stderr is None:
                return
            try:
                for line in iter(proc.stderr.readline, ""):
                    stderr_chunks.append(line)
            finally:
                try:
                    proc.stderr.close()
                except Exception:
                    pass

        t_out = threading.Thread(target=_pump_stdout, daemon=True)
        t_err = threading.Thread(target=_pump_stderr, daemon=True)
        t_out.start()
        t_err.start()

        timed_out = False
        try:
            rc = proc.wait(timeout=eff_timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            self.terminate_process(proc)
            rc = -1
        finally:
            t_out.join(timeout=3.0)
            t_err.join(timeout=2.0)
            if on_process:
                on_process(None)

        duration_ms = int((time.monotonic() - started) * 1000)
        stdout_text = "".join(stdout_chunks)
        stderr_text = "".join(stderr_chunks)

        if timed_out:
            return BackendResult(
                text=f"⏱️ `{self.display_name}` timed out after {eff_timeout}s.",
                session_id=eff_sid,
                is_error=True,
                error_message=f"timeout after {eff_timeout}s",
                exit_code=124,
                duration_ms=duration_ms,
                backend_name=self.name,
            )

        res = self.parse_output(
            stdout=stdout_text,
            stderr=stderr_text,
            returncode=rc,
            prev_session_id=eff_sid,
        )
        res.duration_ms = duration_ms
        res.backend_name = self.name
        return res

    def run_aux_command(self, args: List[str], timeout: int = 20) -> tuple[int, str]:
        """Run a lightweight auxiliary CLI subcommand (models/usage/sessions/doctor)."""
        inner = list(self.command_prefix) + [self.command] + args
        cmd = self._wrap_command(inner, self.workdir)
        popen_kwargs: Dict[str, Any] = {
            "stdin": subprocess.DEVNULL,
            "capture_output": True,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
            "timeout": timeout,
        }
        if os.name == "nt":
            popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            proc = subprocess.run(cmd, **popen_kwargs)
            return proc.returncode, (proc.stdout or proc.stderr or "").strip()
        except Exception as exc:
            return 1, str(exc)

    @staticmethod
    def terminate_process(proc: subprocess.Popen[str]) -> None:
        try:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill()
        except Exception:
            pass
