"""Thread-safe atomic state persistence isolating each backend's session and settings."""

from __future__ import annotations

import datetime
import json
import os
import threading
import time
from typing import Any, Dict, List, Optional


def utc_now_iso() -> str:
    return (
        datetime.datetime.now(datetime.timezone.utc)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z")
    )


def atomic_write_json(path: str, payload: Dict[str, Any]) -> None:
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp_path = f"{path}.tmp.{os.getpid()}.{threading.get_ident()}"
    with open(tmp_path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    os.replace(tmp_path, path)


def load_json_file(path: str, default: Any = None) -> Any:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return default


class StateStore:
    """Thread-safe persistent store isolating sessions & overrides per backend."""

    def __init__(
        self,
        path: str,
        backend_names: List[str],
        default_backend: str = "grok",
        default_lang: str = "zh",
    ) -> None:
        self.path = path
        self.backend_names = list(backend_names)
        self.default_backend = (
            default_backend
            if default_backend in self.backend_names
            else self.backend_names[0]
        )
        self.default_lang = default_lang if default_lang in ("zh", "en") else "zh"
        self._lock = threading.RLock()
        self._state = self._load_or_init()

    @staticmethod
    def _default_session_entry() -> Dict[str, Any]:
        return {
            "session_id": None,
            "turns": 0,
            "epoch": 0,
            "last_used_at": None,
            "model": None,
            "effort": None,
            "mode": None,
            "cwd": None,
            "add_dirs": [],
            "budget_usd": None,
            "max_turns": None,
            "web_search": True,
            "memory": True,
            "worktree": None,
            "fallback_model": None,
            "fork_next": False,
            "total_cost_usd": 0.0,
            "total_input_tokens": 0,
            "total_output_tokens": 0,
        }

    def _load_or_init(self) -> Dict[str, Any]:
        raw = load_json_file(self.path, {})
        if not isinstance(raw, dict):
            raw = {}

        owner = raw.get("owner_chat_id")
        if not isinstance(owner, int):
            owner = None

        active = raw.get("active_backend")
        if active not in self.backend_names:
            active = self.default_backend

        lang = raw.get("lang")
        if lang not in ("zh", "en"):
            lang = self.default_lang

        offset = raw.get("offset", 0)
        if not isinstance(offset, int) or offset < 0:
            offset = 0

        raw_sessions = raw.get("sessions") if isinstance(raw.get("sessions"), dict) else {}
        sessions: Dict[str, Dict[str, Any]] = {}
        for name in self.backend_names:
            base = self._default_session_entry()
            saved = raw_sessions.get(name)
            if isinstance(saved, dict):
                for k, default_v in base.items():
                    if k in saved:
                        base[k] = saved[k]
                if not isinstance(base["session_id"], str) or not base["session_id"].strip():
                    base["session_id"] = None
                if not isinstance(base["add_dirs"], list):
                    base["add_dirs"] = []
                base["turns"] = int(base.get("turns") or 0)
                base["epoch"] = int(base.get("epoch") or 0)
                base["total_cost_usd"] = float(base.get("total_cost_usd") or 0.0)
                base["total_input_tokens"] = int(base.get("total_input_tokens") or 0)
                base["total_output_tokens"] = int(base.get("total_output_tokens") or 0)
            sessions[name] = base

        return {
            "owner_chat_id": owner,
            "active_backend": active,
            "lang": lang,
            "offset": offset,
            "away_mode": bool(raw.get("away_mode", False)),
            "locked": bool(raw.get("locked", False)),
            "last_activity_ts": float(raw.get("last_activity_ts") or time.time()),
            "sessions": sessions,
        }

    def _save_locked(self) -> None:
        atomic_write_json(self.path, self._state)

    def snapshot(self) -> Dict[str, Any]:
        with self._lock:
            return json.loads(json.dumps(self._state))

    def get_owner(self) -> Optional[int]:
        with self._lock:
            return self._state["owner_chat_id"]

    def set_owner(self, chat_id: int) -> None:
        with self._lock:
            self._state["owner_chat_id"] = int(chat_id)
            self._save_locked()

    def get_offset(self) -> int:
        with self._lock:
            return int(self._state["offset"])

    def update_offset(self, update_id: int) -> None:
        with self._lock:
            if update_id > self._state["offset"]:
                self._state["offset"] = int(update_id)
                self._save_locked()

    def get_active_backend(self) -> str:
        with self._lock:
            return str(self._state["active_backend"])

    def set_active_backend(self, backend_name: str) -> None:
        with self._lock:
            if backend_name not in self.backend_names:
                raise ValueError(f"Unknown backend: {backend_name}")
            self._state["active_backend"] = backend_name
            self._save_locked()

    def get_lang(self) -> str:
        with self._lock:
            return str(self._state["lang"])

    def set_lang(self, lang: str) -> None:
        with self._lock:
            self._state["lang"] = "en" if lang == "en" else "zh"
            self._save_locked()

    def is_away(self) -> bool:
        with self._lock:
            return bool(self._state["away_mode"])

    def set_away(self, enabled: bool) -> None:
        with self._lock:
            self._state["away_mode"] = bool(enabled)
            self._save_locked()

    def set_lock_state(self, locked: bool, activity_ts: Optional[float] = None) -> None:
        with self._lock:
            self._state["locked"] = bool(locked)
            if activity_ts is not None:
                self._state["last_activity_ts"] = float(activity_ts)
            self._save_locked()

    def get_session_info(self, backend_name: str) -> Dict[str, Any]:
        with self._lock:
            return json.loads(json.dumps(self._state["sessions"][backend_name]))

    def set_session_field(self, backend_name: str, key: str, value: Any) -> None:
        with self._lock:
            if key not in self._state["sessions"][backend_name]:
                raise KeyError(f"Invalid session field: {key}")
            self._state["sessions"][backend_name][key] = value
            self._save_locked()

    def record_turn_result(
        self,
        backend_name: str,
        expected_epoch: int,
        new_session_id: Optional[str],
        increment_turns: bool = True,
        cost_usd: Optional[float] = None,
        input_tokens: int = 0,
        output_tokens: int = 0,
    ) -> bool:
        with self._lock:
            sess = self._state["sessions"][backend_name]
            if int(sess["epoch"]) != expected_epoch:
                return False
            if new_session_id:
                sess["session_id"] = new_session_id
            if increment_turns:
                sess["turns"] = int(sess["turns"]) + 1
            if cost_usd is not None:
                sess["total_cost_usd"] = float(sess["total_cost_usd"]) + float(cost_usd)
            sess["total_input_tokens"] = int(sess["total_input_tokens"]) + int(input_tokens or 0)
            sess["total_output_tokens"] = int(sess["total_output_tokens"]) + int(output_tokens or 0)
            sess["last_used_at"] = utc_now_iso()
            self._save_locked()
            return True

    def clear_session(self, backend_name: str) -> int:
        """Reset only session_id/turns/epoch for one backend while keeping preferences."""
        with self._lock:
            sess = self._state["sessions"][backend_name]
            new_epoch = int(sess["epoch"]) + 1
            sess["session_id"] = None
            sess["turns"] = 0
            sess["last_used_at"] = None
            sess["worktree"] = None
            sess["epoch"] = new_epoch
            self._save_locked()
            return new_epoch

    def bump_epoch(self, backend_name: str) -> int:
        with self._lock:
            sess = self._state["sessions"][backend_name]
            sess["epoch"] = int(sess["epoch"]) + 1
            self._save_locked()
            return int(sess["epoch"])
