"""Backend registry and factory for GrokHelm."""

from __future__ import annotations

from typing import Any, Dict

from grokhelm.backends.antigravity import AntigravityBackend
from grokhelm.backends.base import BackendResult, BaseBackend, StreamEvent
from grokhelm.backends.claude import ClaudeBackend
from grokhelm.backends.codex import CodexBackend
from grokhelm.backends.grok import GrokBackend
from grokhelm.i18n import BACKEND_ORDER


BACKEND_CLASSES: Dict[str, type[BaseBackend]] = {
    "grok": GrokBackend,
    "claude": ClaudeBackend,
    "codex": CodexBackend,
    "antigravity": AntigravityBackend,
}


def build_backends(config: Dict[str, Any]) -> Dict[str, BaseBackend]:
    """Instantiate all backends in canonical order; disabled/missing ones remain inspectable."""
    raw_cfg = config.get("backends") or {}
    instances: Dict[str, BaseBackend] = {}
    for name in BACKEND_ORDER:
        cls = BACKEND_CLASSES[name]
        b_cfg = dict(raw_cfg.get(name) or {})
        if "workdir" not in b_cfg and config.get("default_workdir"):
            b_cfg["workdir"] = config["default_workdir"]
        instances[name] = cls(b_cfg)
    return instances


__all__ = [
    "AntigravityBackend",
    "BACKEND_CLASSES",
    "BackendResult",
    "BaseBackend",
    "ClaudeBackend",
    "CodexBackend",
    "GrokBackend",
    "StreamEvent",
    "build_backends",
]
