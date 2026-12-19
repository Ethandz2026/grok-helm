#!/usr/bin/env python3
"""GrokHelm CLI entrypoint (--config, --check-env, --wizard, --version)."""

from __future__ import annotations

import argparse
import json
import os
import secrets
import signal
import sys
from typing import Any, Dict, List, Optional

from grokhelm import __version__
from grokhelm.app import GrokHelmApp
from grokhelm.backends import build_backends
from grokhelm.i18n import BACKEND_META, BACKEND_ORDER
from grokhelm.security import mask_secret


def load_config(path: str) -> Dict[str, Any]:
    with open(path, "r", encoding="utf-8") as fh:
        data = json.load(fh)
    if not isinstance(data, dict):
        raise ValueError("config.json root must be a JSON object")
    return data


def check_environment(config: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    cfg = config or {}
    backends = build_backends(cfg)
    report: Dict[str, Any] = {
        "grokhelm_version": __version__,
        "python": sys.version.split()[0],
        "backends": {},
    }
    for name in BACKEND_ORDER:
        be = backends[name]
        report["backends"][name] = {
            "display": BACKEND_META[name]["full"],
            "enabled": be.enabled,
            "available": be.is_available(),
            "detail": be.availability_detail(),
        }
    return report


def run_wizard(out_path: str) -> int:
    print("🧭 GrokHelm 60-Second Setup Wizard")
    token = input("1. Enter Telegram Bot Token (from @BotFather): ").strip()
    if not token:
        print("Aborted: bot_token is required.", file=sys.stderr)
        return 2
    default_code = f"GH-{secrets.token_hex(3).upper()}"
    pairing = input(f"2. Pairing code [{default_code}]: ").strip() or default_code
    lang = (input("3. Default UI language (zh/en) [zh]: ").strip() or "zh").lower()
    if lang not in ("zh", "en"):
        lang = "zh"
    proxy = input("4. Optional HTTP/HTTPS proxy URL (blank for none): ").strip() or None

    example_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.example.json")
    cfg = load_config(example_path) if os.path.exists(example_path) else {}
    cfg["bot_token"] = token
    cfg["pairing_code"] = pairing
    cfg["unlock_code"] = pairing
    cfg["default_lang"] = lang
    if proxy:
        cfg["proxy_url"] = proxy

    with open(out_path, "w", encoding="utf-8") as fh:
        json.dump(cfg, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    print(f"✅ Wrote {out_path}")
    print(f"Next: run `python grokhelm.py -c {out_path}`, then send `/start {pairing}` to your bot.")
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="GrokHelm — Grok-First Multi-Agent Telegram Mobile Cockpit"
    )
    parser.add_argument(
        "-c",
        "--config",
        default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.json"),
        help="Path to config.json",
    )
    parser.add_argument("--check-env", action="store_true", help="Inspect available CLI backends")
    parser.add_argument("--wizard", action="store_true", help="Interactive 60s config.json wizard")
    parser.add_argument("-v", "--version", action="store_true", help="Show version")
    args = parser.parse_args(argv)

    if args.version:
        print(f"GrokHelm {__version__}")
        return 0

    if args.wizard:
        return run_wizard(args.config)

    cfg: Dict[str, Any] = {}
    if os.path.exists(args.config):
        cfg = load_config(args.config)

    if args.check_env:
        print(json.dumps(check_environment(cfg), ensure_ascii=False, indent=2))
        return 0

    if not cfg:
        print(
            f"Config not found: {args.config}\nRun `python grokhelm.py --wizard` or copy config.example.json.",
            file=sys.stderr,
        )
        return 2

    app = GrokHelmApp(cfg, base_dir=os.path.dirname(os.path.abspath(args.config)))

    def _on_signal(_signum: int, _frame: Any) -> None:
        app.stop_event.set()

    for sig_name in ("SIGINT", "SIGTERM"):
        sig = getattr(signal, sig_name, None)
        if sig is not None:
            signal.signal(sig, _on_signal)

    try:
        app.run_forever()
    except KeyboardInterrupt:
        app.shutdown()
    except Exception as exc:
        print(mask_secret(f"GrokHelm exited with error: {exc}", [cfg.get("bot_token", "")]), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
