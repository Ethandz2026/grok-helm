"""Security primitives: secret redaction, singleton port lock, path sandbox, inactivity lock."""

from __future__ import annotations

import logging
import os
import re
import socket
import threading
import time
from typing import Iterable, List, Optional


SECRET_PATTERNS = (
    ("telegram_bot_token", re.compile(r"\b(bot)?\d{6,12}:[A-Za-z0-9_-]{20,}\b")),
    ("sk_key", re.compile(r"\bsk-[A-Za-z0-9_-]{16,}\b")),
    ("xai_key", re.compile(r"\bxai-[A-Za-z0-9_-]{16,}\b")),
    ("github_pat", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b")),
)


def mask_secret(text: object, secrets: Iterable[str] = ()) -> str:
    """Redact explicit secret strings and token-shaped patterns."""
    out = "" if text is None else str(text)
    for secret in secrets:
        if secret:
            out = out.replace(secret, "***REDACTED***")
    for _, pattern in SECRET_PATTERNS:
        out = pattern.sub("***REDACTED***", out)
    return out


class TokenMaskFilter(logging.Filter):
    """Logging filter that strips secrets from messages, args, and exceptions."""

    def __init__(self, secrets: Iterable[str] = ()) -> None:
        super().__init__()
        self.secrets: List[str] = [s for s in secrets if s]

    def update_secrets(self, secrets: Iterable[str]) -> None:
        self.secrets = [s for s in secrets if s]

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = mask_secret(record.msg, self.secrets)
        if record.args:
            if isinstance(record.args, dict):
                record.args = {
                    k: (mask_secret(v, self.secrets) if isinstance(v, str) else v)
                    for k, v in record.args.items()
                }
            elif isinstance(record.args, tuple):
                record.args = tuple(
                    (mask_secret(a, self.secrets) if isinstance(a, str) else a)
                    for a in record.args
                )
        if record.exc_text:
            record.exc_text = mask_secret(record.exc_text, self.secrets)
        return True


class SingletonLock:
    """Loopback TCP port lock preventing duplicate bot polling instances."""

    def __init__(self, port: int) -> None:
        self.port = int(port)
        self._sock: Optional[socket.socket] = None

    def acquire(self) -> None:
        if self.port <= 0:
            return
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        if os.name == "nt" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            sock.bind(("127.0.0.1", self.port))
            sock.listen(1)
        except OSError as exc:
            sock.close()
            raise RuntimeError(
                f"Singleton lock port {self.port} is already in use"
            ) from exc
        self._sock = sock

    def release(self) -> None:
        if self._sock is not None:
            try:
                self._sock.close()
            finally:
                self._sock = None


def sandbox_resolve_path(
    base_dir: str,
    user_path: str,
    allowed_roots: Optional[Iterable[str]] = None,
) -> str:
    """Resolve user_path safely, blocking traversal outside allowed_roots."""
    raw = (user_path or "").strip()
    if not raw:
        raise ValueError("Empty path is not allowed")
    base_real = os.path.realpath(os.path.expanduser(base_dir))
    expanded = os.path.expanduser(raw)
    candidate = expanded if os.path.isabs(expanded) else os.path.join(base_real, expanded)
    resolved = os.path.realpath(candidate)

    roots = [os.path.realpath(os.path.expanduser(r)) for r in (allowed_roots or [base_real])]
    for root in roots:
        try:
            if os.path.commonpath([resolved, root]) == root:
                return resolved
        except ValueError:
            continue
    raise PermissionError(f"Path '{user_path}' is outside allowed sandbox roots")


class InactivityLock:
    """Thread-safe inactivity/manual lock guard protecting remote terminal access."""

    def __init__(
        self,
        unlock_code: str = "",
        inactivity_lock_sec: int = 0,
        initially_locked: bool = False,
        last_activity_ts: Optional[float] = None,
    ) -> None:
        self._lock = threading.Lock()
        self.unlock_code = str(unlock_code or "").strip()
        self.inactivity_lock_sec = max(0, int(inactivity_lock_sec or 0))
        self.locked = bool(initially_locked)
        self.last_activity_ts = (
            float(last_activity_ts) if last_activity_ts is not None else time.time()
        )

    def touch(self, now: Optional[float] = None) -> None:
        with self._lock:
            self.last_activity_ts = float(now if now is not None else time.time())

    def check_locked(self, now: Optional[float] = None) -> bool:
        """Evaluate inactivity timeout and return current lock status."""
        cur = float(now if now is not None else time.time())
        with self._lock:
            if (
                not self.locked
                and self.inactivity_lock_sec > 0
                and (cur - self.last_activity_ts) >= self.inactivity_lock_sec
            ):
                self.locked = True
            return self.locked

    def lock_now(self) -> None:
        with self._lock:
            self.locked = True

    def unlock(self, code: str) -> bool:
        with self._lock:
            if not self.unlock_code:
                self.locked = False
                self.last_activity_ts = time.time()
                return True
            if code.strip() == self.unlock_code:
                self.locked = False
                self.last_activity_ts = time.time()
                return True
            return False
