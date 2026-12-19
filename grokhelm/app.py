"""GrokHelm core application: button-first UI, streaming, Agent Bus, media, and security."""

from __future__ import annotations

from dataclasses import dataclass, field
import json
import logging
from logging.handlers import RotatingFileHandler
import os
import queue
import subprocess
import sys
import threading
import time
from typing import Any, Dict, List, Optional

from grokhelm.backends import BackendResult, BaseBackend, StreamEvent, build_backends
from grokhelm.backends.savant import (
    DEFAULT_SAVANT_TIMEOUT_S,
    SavantRateLimitError,
    SavantTimeoutError,
    summarize_history_detailed,
)
from grokhelm.bus import AgentBus
from grokhelm.formatting import format_telemetry_footer
from grokhelm.i18n import (
    BACKEND_META,
    BACKEND_ORDER,
    backend_callsign,
    get_bot_commands,
    normalize_lang,
    t,
)
from grokhelm.media import MediaManager, VoiceTranscriber
from grokhelm.security import (
    InactivityLock,
    SingletonLock,
    TokenMaskFilter,
    mask_secret,
    sandbox_resolve_path,
)
from grokhelm.state import StateStore, atomic_write_json, utc_now_iso
from grokhelm.telegram_client import (
    DEFAULT_CHUNK_SIZE,
    MAX_DOWNLOAD_BYTES,
    TelegramClient,
    TelegramTransport,
    UrllibTelegramTransport,
)


DEFAULT_LOCK_PORT = 51968
DEFAULT_POLL_TIMEOUT_SEC = 25
DEFAULT_HEARTBEAT_INTERVAL_SEC = 30
MAX_IDLE_POLL_ERRORS = 240
STREAM_EDIT_INTERVAL_SEC = 1.5


@dataclass
class QueuedTask:
    chat_id: int
    reply_to: Optional[int]
    prompt: str
    kind: str  # chat | ask | fan | chain | ping
    backend_name: str
    epoch: int
    targets: List[str] = field(default_factory=list)
    attachments: Optional[Dict[str, List[str]]] = None
    extra: Dict[str, Any] = field(default_factory=dict)


class GrokHelmApp:
    """Main GrokHelm Telegram Cockpit orchestrator."""

    def __init__(
        self,
        config: Dict[str, Any],
        base_dir: Optional[str] = None,
        transport: Optional[TelegramTransport] = None,
        backends: Optional[Dict[str, BaseBackend]] = None,
        voice_transcriber: Optional[VoiceTranscriber] = None,
    ) -> None:
        self.config = dict(config)
        self.base_dir = os.path.abspath(base_dir or os.getcwd())
        self.bot_token = str(self.config.get("bot_token") or "").strip()
        self.pairing_code = str(self.config.get("pairing_code") or "").strip()
        self.unlock_code = str(
            self.config.get("unlock_code") or self.pairing_code or ""
        ).strip()
        self.lock_port = int(self.config.get("lock_port", DEFAULT_LOCK_PORT))
        self.poll_timeout = int(
            self.config.get("poll_timeout_sec", DEFAULT_POLL_TIMEOUT_SEC)
        )
        self.heartbeat_interval = int(
            self.config.get("heartbeat_interval_sec", DEFAULT_HEARTBEAT_INTERVAL_SEC)
        )
        self.chunk_size = int(self.config.get("chunk_size", DEFAULT_CHUNK_SIZE))
        self.allowed_roots: List[str] = [
            os.path.realpath(os.path.expanduser(r))
            for r in (self.config.get("allowed_roots") or [self.base_dir, os.path.expanduser("~")])
        ]

        self.state_path = self._resolve_path(self.config.get("state_path", "state.json"))
        self.log_path = self._resolve_path(self.config.get("log_path", "bridge.log"))
        self.heartbeat_path = self._resolve_path(
            self.config.get("heartbeat_path", ".heartbeat")
        )
        self.inbox_dir = self._resolve_path(self.config.get("inbox_dir", "inbox"))

        self._secrets: List[str] = [
            s
            for s in (
                self.bot_token,
                self.pairing_code,
                self.unlock_code,
                str((self.config.get("voice") or {}).get("api_key") or ""),
            )
            if s
        ]
        self.log = self._setup_logger()

        self.backends: Dict[str, BaseBackend] = (
            dict(backends) if backends is not None else build_backends(self.config)
        )
        if not self.backends:
            raise ValueError("At least one backend adapter must be registered")

        default_backend = str(self.config.get("default_backend") or "grok")
        default_lang = normalize_lang(str(self.config.get("default_lang") or "zh"))
        self.state = StateStore(
            path=self.state_path,
            backend_names=list(self.backends.keys()),
            default_backend=default_backend,
            default_lang=default_lang,
        )

        snap = self.state.snapshot()
        self.inactivity_lock = InactivityLock(
            unlock_code=self.unlock_code,
            inactivity_lock_sec=int(self.config.get("inactivity_lock_sec", 0)),
            initially_locked=bool(snap.get("locked", False)),
            last_activity_ts=snap.get("last_activity_ts"),
        )

        if transport is None:
            if not self.bot_token or self.bot_token == "YOUR_TELEGRAM_BOT_TOKEN_HERE":
                raise ValueError("config.json is missing a valid bot_token")
            transport = UrllibTelegramTransport(
                self.bot_token,
                proxy_url=self.config.get("proxy_url") or None,
            )

        self.tg = TelegramClient(
            transport=transport,
            chunk_size=self.chunk_size,
            logger=self.log,
            secrets=self._secrets,
        )
        self.media = MediaManager(
            self.inbox_dir,
            max_bytes=int(self.config.get("max_attachment_bytes", MAX_DOWNLOAD_BYTES)),
        )
        self.voice = voice_transcriber or VoiceTranscriber(self.config.get("voice"))
        bus_cfg = self.config.get("bus") or {}
        self.bus = AgentBus(
            backends=self.backends,
            chain_max_rounds=int(bus_cfg.get("chain_max_rounds", 2)),
            chain_max_budget_usd=float(bus_cfg.get("chain_max_budget_usd", 1.0)),
        )

        self.work_queue: queue.Queue[Optional[QueuedTask]] = queue.Queue()
        self.stop_event = threading.Event()
        self._lock_guard = SingletonLock(self.lock_port)

        self._exec_lock = threading.Lock()
        self._active_proc: Optional[subprocess.Popen[str]] = None
        self._active_task_backend: Optional[str] = None
        self._active_started_at: Optional[float] = None
        self._stop_requested: bool = False

        self._worker_thread: Optional[threading.Thread] = None
        self._heartbeat_thread: Optional[threading.Thread] = None

    def _resolve_path(self, raw_path: str) -> str:
        if os.path.isabs(raw_path):
            return raw_path
        return os.path.join(self.base_dir, raw_path)

    def _setup_logger(self) -> logging.Logger:
        logger = logging.getLogger(f"grokhelm.{id(self)}")
        logger.setLevel(logging.INFO)
        logger.propagate = False
        logger.handlers.clear()

        mask_filter = TokenMaskFilter(self._secrets)
        fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s")

        log_dir = os.path.dirname(os.path.abspath(self.log_path))
        if log_dir:
            os.makedirs(log_dir, exist_ok=True)

        fh = RotatingFileHandler(
            self.log_path,
            maxBytes=2 * 1024 * 1024,
            backupCount=3,
            encoding="utf-8",
        )
        fh.setFormatter(fmt)
        fh.addFilter(mask_filter)
        logger.addHandler(fh)

        sh = logging.StreamHandler(sys.stderr)
        sh.setFormatter(fmt)
        sh.addFilter(mask_filter)
        logger.addHandler(sh)
        return logger

    def write_heartbeat(self) -> None:
        payload = {
            "ts": int(time.time()),
            "utc": utc_now_iso(),
            "active_backend": self.state.get_active_backend(),
            "queue_size": self.work_queue.qsize(),
        }
        try:
            atomic_write_json(self.heartbeat_path, payload)
        except Exception as exc:
            self.log.warning("heartbeat write failed: %s", exc)

    def start_background_threads(self) -> None:
        if self._worker_thread is None or not self._worker_thread.is_alive():
            self._worker_thread = threading.Thread(
                target=self._worker_loop, name="grokhelm-worker", daemon=True
            )
            self._worker_thread.start()
        if self._heartbeat_thread is None or not self._heartbeat_thread.is_alive():
            self._heartbeat_thread = threading.Thread(
                target=self._heartbeat_loop, name="grokhelm-heartbeat", daemon=True
            )
            self._heartbeat_thread.start()

    def shutdown(self, wait_worker: bool = True) -> None:
        self.stop_event.set()
        self._terminate_current_task()
        self.work_queue.put(None)
        if wait_worker and self._worker_thread is not None:
            self._worker_thread.join(timeout=5)
        if wait_worker and self._heartbeat_thread is not None:
            self._heartbeat_thread.join(timeout=2)
        self._lock_guard.release()
        for handler in list(self.log.handlers):
            try:
                handler.flush()
                handler.close()
            except Exception:
                pass
        self.log.handlers.clear()

    def _heartbeat_loop(self) -> None:
        while not self.stop_event.is_set():
            self.write_heartbeat()
            self.stop_event.wait(self.heartbeat_interval)

    def _set_active_proc(self, proc: Optional[subprocess.Popen[str]]) -> None:
        with self._exec_lock:
            self._active_proc = proc

    def _terminate_current_task(self) -> bool:
        with self._exec_lock:
            self._stop_requested = True
            proc = self._active_proc
            task_backend = self._active_task_backend
        if task_backend:
            self.state.bump_epoch(task_backend)
        if proc is not None and proc.poll() is None:
            BaseBackend.terminate_process(proc)
            return True
        return False

    # ------------------------------------------------------------------
    # Button-First Keyboards & Inline Control Panel
    # ------------------------------------------------------------------

    def reply_keyboard(self, lang: Optional[str] = None) -> Dict[str, Any]:
        cur_lang = normalize_lang(lang or self.state.get_lang())
        active = self.state.get_active_backend()
        row1 = []
        for name in BACKEND_ORDER:
            if name not in self.backends:
                continue
            be = self.backends[name]
            meta = BACKEND_META[name]
            if name == active:
                prefix = "✅ "
            elif not be.is_available():
                prefix = "⚪ "
            else:
                prefix = ""
            row1.append({"text": f"{prefix}{meta['icon']} {meta['label']}"})

        row2 = [
            {"text": t(cur_lang, "btn_panel")},
            {"text": t(cur_lang, "btn_new")},
            {"text": t(cur_lang, "btn_status")},
            {"text": t(cur_lang, "btn_stop")},
        ]
        return {
            "keyboard": [row1, row2],
            "resize_keyboard": True,
            "is_persistent": True,
        }

    def _match_reply_button(self, text: str) -> Optional[tuple[str, str]]:
        cleaned = (text or "").strip()
        if not cleaned:
            return None
        stripped = cleaned
        for prefix in ("✅ ", "⚪ "):
            if stripped.startswith(prefix):
                stripped = stripped[len(prefix) :].strip()
                break

        for name in BACKEND_ORDER:
            meta = BACKEND_META[name]
            expected = f"{meta['icon']} {meta['label']}"
            if stripped == expected:
                return ("backend", name)

        for lang in ("zh", "en"):
            if cleaned == t(lang, "btn_panel"):
                return ("cmd", "menu")
            if cleaned == t(lang, "btn_new"):
                return ("cmd", "new")
            if cleaned == t(lang, "btn_status"):
                return ("cmd", "status")
            if cleaned == t(lang, "btn_stop"):
                return ("cmd", "stop")
        return None

    def _menu_content(self, page: str = "root") -> tuple[str, Dict[str, Any]]:
        lang = self.state.get_lang()
        active = self.state.get_active_backend()
        meta = BACKEND_META[active]
        sess = self.state.get_session_info(active)
        be = self.backends[active]
        header = t(lang, "panel_title", icon=meta["icon"], label=meta["label"], lang_disp=lang.upper())

        if page == "backends":
            rows = []
            for name in BACKEND_ORDER:
                if name not in self.backends:
                    continue
                b = self.backends[name]
                m = BACKEND_META[name]
                mark = "✅ " if name == active else ("⚪ " if not b.is_available() else "")
                s_info = self.state.get_session_info(name)
                sid_s = s_info["session_id"][:6] if s_info["session_id"] else "new"
                rows.append([{"text": f"{mark}{m['icon']} {m['full']} ({sid_s})", "callback_data": f"be:{name}"}])
            rows.append([{"text": t(lang, "btn_back"), "callback_data": "m:root"}])
            return header, {"inline_keyboard": rows}

        if page == "effort":
            cur_eff = sess.get("effort") or be.default_effort or "default"
            rows = [
                [{"text": f"{'✅ ' if cur_eff == val else ''}{val}", "callback_data": f"eff:{val}"}]
                for val in ("low", "medium", "high", "xhigh", "max", "default")
            ]
            rows.append([{"text": t(lang, "btn_back"), "callback_data": "m:root"}])
            return f"{header}\nEffort: `{cur_eff}`", {"inline_keyboard": rows}

        if page == "mode":
            cur_mode = sess.get("mode") or be.default_mode or "default"
            rows = [
                [{"text": f"{'✅ ' if cur_mode == val else ''}{val}", "callback_data": f"mode:{val}"}]
                for val in ("default", "plan", "acceptEdits", "auto", "dontAsk", "bypassPermissions")
            ]
            rows.append([{"text": t(lang, "btn_back"), "callback_data": "m:root"}])
            return f"{header}\nPermission Mode: `{cur_mode}`", {"inline_keyboard": rows}

        if page == "lang":
            rows = [
                [
                    {"text": f"{'✅ ' if lang == 'zh' else ''}🇨🇳 简体中文", "callback_data": "lang:zh"},
                    {"text": f"{'✅ ' if lang == 'en' else ''}🇺🇸 English", "callback_data": "lang:en"},
                ],
                [{"text": t(lang, "btn_back"), "callback_data": "m:root"}],
            ]
            return header, {"inline_keyboard": rows}

        if page == "tools":
            rows = [
                [
                    {"text": "🖥️ Handback", "callback_data": "bus:handback"},
                    {"text": "💰 Cost", "callback_data": "bus:cost"},
                ],
                [
                    {"text": "🩺 Doctor", "callback_data": "bus:doctor"},
                    {"text": "🚶 Away", "callback_data": "bus:away"},
                ],
                [
                    {"text": "🔒 Lock", "callback_data": "bus:lock"},
                    {"text": t(lang, "btn_back"), "callback_data": "m:root"},
                ],
            ]
            return header, {"inline_keyboard": rows}

        # root page
        rows = [
            [
                {"text": "🤖 Engines / 切换引擎", "callback_data": "m:backends"},
                {"text": "📡 " + t(lang, "live_ping_btn").lstrip("📡 "), "callback_data": f"ping:{active}"},
            ],
            [
                {"text": "🧠 Effort", "callback_data": "m:effort"},
                {"text": "🛡️ Mode", "callback_data": "m:mode"},
            ],
            [
                {"text": "🌐 中文 / EN", "callback_data": "m:lang"},
                {"text": "🧰 Tools & Cost", "callback_data": "m:tools"},
            ],
        ]
        cur_eff = sess.get("effort") or be.default_effort or "default"
        cur_mode = sess.get("mode") or be.default_mode or "default"
        cur_cwd = sess.get("cwd") or be.workdir or self.base_dir
        body = (
            f"{header}\n"
            f"• Model: `{sess.get('model') or be.default_model or 'default'}` | Effort: `{cur_eff}` | Mode: `{cur_mode}`\n"
            f"• CWD: `{cur_cwd}`\n"
            f"• Agent Bus: `/ask` · `/fan` · `/chain` · `/handback`"
        )
        return body, {"inline_keyboard": rows}

    def _switch_backend(self, chat_id: int, target: str) -> None:
        lang = self.state.get_lang()
        if target not in self.backends:
            self.tg.send_text(
                chat_id,
                t(lang, "backend_unknown", name=target, choices="|".join(self.backends.keys())),
                reply_markup=self.reply_keyboard(lang),
            )
            return

        be = self.backends[target]
        if not be.is_available():
            meta = BACKEND_META[target]
            self.tg.send_text(
                chat_id,
                t(lang, "backend_unavailable", label=meta["full"], status=be.availability_detail()),
                reply_markup=self.reply_keyboard(lang),
            )
            return

        self.state.set_active_backend(target)
        sess = self.state.get_session_info(target)
        if sess["session_id"]:
            hint = t(lang, "session_existing", sid=sess["session_id"][:8], turns=sess["turns"])
        else:
            hint = t(lang, "session_fresh")

        callsign = backend_callsign(target, lang)
        msg = t(lang, "switched_callsign", callsign=callsign, session_hint=hint)
        # First refresh persistent keyboard via reply_markup or send inline Live Ping on message
        self.tg.send_text(
            chat_id,
            msg,
            reply_markup={
                "inline_keyboard": [
                    [{"text": t(lang, "live_ping_btn"), "callback_data": f"ping:{target}"}]
                ]
            },
        )
        self.tg.send_text(chat_id, f"🧭 Helm → {BACKEND_META[target]['icon']} {BACKEND_META[target]['label']}", reply_markup=self.reply_keyboard(lang))

    # ------------------------------------------------------------------
    # Worker Loop & Live Streaming Execution
    # ------------------------------------------------------------------

    def _worker_loop(self) -> None:
        while not self.stop_event.is_set():
            task = self.work_queue.get()
            try:
                if task is None:
                    return
                if task.kind == "fan":
                    self._execute_fan_task(task)
                elif task.kind == "chain":
                    self._execute_chain_task(task)
                else:
                    self._execute_single_task(task)
            except Exception as exc:
                self.log.exception("worker exception: %s", exc)
                try:
                    self.tg.send_text(
                        task.chat_id,
                        f"❌ Error: {mask_secret(str(exc), self._secrets)}",
                        reply_to=task.reply_to,
                    )
                except Exception:
                    pass
            finally:
                self.work_queue.task_done()

    def _build_overrides(self, backend_name: str) -> Dict[str, Any]:
        sess = self.state.get_session_info(backend_name)
        ov: Dict[str, Any] = {
            "model": sess.get("model"),
            "effort": sess.get("effort"),
            "mode": sess.get("mode"),
            "cwd": sess.get("cwd"),
            "add_dirs": list(sess.get("add_dirs") or []),
            "budget_usd": sess.get("budget_usd"),
            "max_turns": sess.get("max_turns"),
            "web_search": sess.get("web_search", True),
            "memory": sess.get("memory", True),
            "worktree": sess.get("worktree"),
            "fallback_model": sess.get("fallback_model"),
            "fork_next": sess.get("fork_next", False),
        }
        return ov

    def _execute_single_task(self, task: QueuedTask) -> None:
        lang = self.state.get_lang()
        be = self.backends[task.backend_name]
        meta = BACKEND_META[task.backend_name]
        sess = self.state.get_session_info(task.backend_name)

        if task.kind == "chat" and int(sess["epoch"]) != task.epoch:
            self.log.info("skip stale task for %s", task.backend_name)
            return

        with self._exec_lock:
            self._stop_requested = False
            self._active_task_backend = task.backend_name
            self._active_started_at = time.monotonic()

        placeholder_id = self.tg.send_html_or_plain(
            task.chat_id,
            t(lang, "ack_running", icon=meta["icon"], label=meta["label"]),
            reply_to=task.reply_to,
        )

        last_push = time.monotonic()
        preview_chunks: List[str] = []
        last_tool = ""
        is_thinking = False
        stream_lock = threading.Lock()
        started_at = time.monotonic()

        def on_event(evt: StreamEvent) -> None:
            nonlocal last_push, last_tool, is_thinking
            with stream_lock:
                if evt.kind == "thinking":
                    is_thinking = True
                elif evt.kind == "tool":
                    last_tool = evt.tool_name
                elif evt.kind == "delta" and evt.text:
                    preview_chunks.append(evt.text)
                now = time.monotonic()
                if placeholder_id is None or (now - last_push) < STREAM_EDIT_INTERVAL_SEC:
                    return
                last_push = now
                elapsed = int(now - started_at)
                preview_text = "".join(preview_chunks).strip()
                if preview_text:
                    status_msg = t(
                        lang,
                        "stream_prefix",
                        icon=meta["icon"],
                        label=meta["label"],
                        elapsed=elapsed,
                        preview=preview_text[-2600:],
                    )
                elif last_tool:
                    status_msg = t(
                        lang,
                        "tool_status",
                        icon=meta["icon"],
                        label=meta["label"],
                        tool=last_tool,
                        elapsed=elapsed,
                    )
                elif is_thinking:
                    status_msg = t(
                        lang,
                        "thinking_status",
                        icon=meta["icon"],
                        label=meta["label"],
                        elapsed=elapsed,
                    )
                else:
                    return
            self.tg.edit_html_or_plain(task.chat_id, placeholder_id, status_msg)

        try:
            ov = self._build_overrides(task.backend_name)
            res: BackendResult = be.run(
                prompt=task.prompt,
                session_id=sess["session_id"] if task.kind != "ping" else None,
                overrides=ov,
                attachments=task.attachments,
                read_only=bool(task.extra.get("read_only", False)),
                on_event=on_event,
                on_process=self._set_active_proc,
            )
            with self._exec_lock:
                stopped = self._stop_requested

            if stopped:
                self.log.info("task aborted by /stop for %s", task.backend_name)
                return

            if task.kind != "ping" and res.session_id:
                self.state.record_turn_result(
                    backend_name=task.backend_name,
                    expected_epoch=task.epoch,
                    new_session_id=res.session_id,
                    increment_turns=(not res.is_error),
                    cost_usd=res.cost_usd,
                    input_tokens=res.input_tokens,
                    output_tokens=res.output_tokens,
                )
                if not res.is_error:
                    self.state.set_session_field(task.backend_name, "fork_next", False)

            footer = format_telemetry_footer(res, meta["icon"])
            final_md = f"{meta['icon']} **{meta['label']}**\n\n{res.text}\n\n`{footer}`"
            self.tg.deliver_with_retry(
                task.chat_id,
                placeholder_id,
                final_md,
                reply_to=task.reply_to,
            )
        finally:
            with self._exec_lock:
                self._active_proc = None
                self._active_task_backend = None
                self._active_started_at = None
                self._stop_requested = False

    def _execute_fan_task(self, task: QueuedTask) -> None:
        lang = self.state.get_lang()
        targets = task.targets
        placeholder_id = self.tg.send_html_or_plain(
            task.chat_id,
            t(lang, "fan_header", prompt=task.prompt[:200]),
            reply_to=task.reply_to,
        )
        sids = {n: self.state.get_session_info(n)["session_id"] for n in targets}
        ovs = {n: self._build_overrides(n) for n in targets}
        rec = self.bus.run_fan(targets, task.prompt, session_ids=sids, overrides_by_agent=ovs)

        sections = [t(lang, "fan_header", prompt=task.prompt[:200])]
        vote_row = []
        for name, res in rec.results.items():
            m = BACKEND_META[name]
            footer = format_telemetry_footer(res, m["icon"])
            sections.append(f"### {m['icon']} {m['full']}\n{res.text}\n`{footer}`")
            if not res.is_error:
                vote_row.append({"text": f"👍 {m['label']}", "callback_data": f"vote:{rec.arena_id}:{name}"})

        markup = None
        if vote_row:
            markup = {
                "inline_keyboard": [
                    vote_row,
                    [{"text": "🧬 Synthesize Best", "callback_data": f"synth:{rec.arena_id}"}],
                ]
            }
        self.tg.deliver_with_retry(
            task.chat_id,
            placeholder_id,
            "\n\n".join(sections),
            reply_to=task.reply_to,
            reply_markup=markup,
        )

    def _execute_chain_task(self, task: QueuedTask) -> None:
        lang = self.state.get_lang()
        route = task.targets
        route_str = " → ".join(BACKEND_META[n]["label"] for n in route[: self.bus.chain_max_rounds])
        placeholder_id = self.tg.send_html_or_plain(
            task.chat_id,
            t(
                lang,
                "chain_header",
                route=route_str,
                max_rounds=self.bus.chain_max_rounds,
                max_budget=self.bus.chain_max_budget_usd,
            ),
            reply_to=task.reply_to,
        )
        sids = {n: self.state.get_session_info(n)["session_id"] for n in route}
        ovs = {n: self._build_overrides(n) for n in route}
        history, total_cost, halted_budget = self.bus.run_chain(
            route, task.prompt, session_ids=sids, overrides_by_agent=ovs
        )

        sections = [
            t(
                lang,
                "chain_header",
                route=route_str,
                max_rounds=self.bus.chain_max_rounds,
                max_budget=self.bus.chain_max_budget_usd,
            )
        ]
        for idx, (name, res) in enumerate(history, 1):
            m = BACKEND_META[name]
            footer = format_telemetry_footer(res, m["icon"])
            sections.append(f"**Stage {idx}: {m['icon']} {m['full']}**\n{res.text}\n`{footer}`")
        if halted_budget:
            sections.append(f"⚠️ Budget fuse triggered at `${total_cost:.4f}`.")

        self.tg.deliver_with_retry(
            task.chat_id,
            placeholder_id,
            "\n\n".join(sections),
            reply_to=task.reply_to,
        )

    # ------------------------------------------------------------------
    # Command & Update Dispatch
    # ------------------------------------------------------------------

    def format_status(self) -> str:
        lang = self.state.get_lang()
        snap = self.state.snapshot()
        active = snap["active_backend"]
        with self._exec_lock:
            busy_be = self._active_task_backend
            started_at = self._active_started_at
        if busy_be and started_at is not None:
            run_s = f"🏃 {busy_be} ({round(time.monotonic() - started_at, 1)}s)"
        else:
            run_s = "💤 Idle" if lang == "en" else "💤 空闲"

        lines = [
            f"**GrokHelm Status** | {run_s} | Queue: {self.work_queue.qsize()} | Lang: `{lang}` | Away: `{snap['away_mode']}`",
            f"Helm: {BACKEND_META[active]['icon']} **{BACKEND_META[active]['full']}**",
        ]
        for name in BACKEND_ORDER:
            if name not in self.backends:
                continue
            be = self.backends[name]
            m = BACKEND_META[name]
            s = snap["sessions"][name]
            sid_s = s["session_id"][:8] if s["session_id"] else "none"
            avail = "✅" if be.is_available() else "⚪"
            mark = "👉 " if name == active else "   "
            lines.append(
                f"{mark}{avail} **{m['label']}** (`{be.availability_detail()}`): "
                f"sid=`{sid_s}` · turns={s['turns']} · cost=`${s['total_cost_usd']:.4f}`"
            )
        return "\n".join(lines)

    def format_cost(self) -> str:
        snap = self.state.snapshot()
        lines = ["💰 **Session Spend & Token Telemetry**"]
        grand = 0.0
        for name in BACKEND_ORDER:
            if name not in self.backends:
                continue
            s = snap["sessions"][name]
            m = BACKEND_META[name]
            cost = float(s.get("total_cost_usd") or 0.0)
            grand += cost
            lines.append(
                f"• {m['icon']} {m['label']}: `${cost:.4f}` "
                f"(in={s.get('total_input_tokens', 0)}, out={s.get('total_output_tokens', 0)})"
            )
        lines.append(f"**Total**: `${grand:.4f}`")
        return "\n".join(lines)

    def _savant_history_text(self) -> str:
        """Build the sanitized live telemetry + historical ledger passed to Savant in one pass."""
        snap = self.state.snapshot()
        lines = [
            "GROKHELM SHARED TASK LEDGER (sanitized, live telemetry)",
            f"active_backend={snap['active_backend']} lang={snap['lang']} "
            f"away_mode={snap['away_mode']} queue_depth={self.work_queue.qsize()}",
        ]
        for name in BACKEND_ORDER:
            if name not in self.backends:
                continue
            s = snap["sessions"][name]
            lines.append(
                f"agent={name} available={self.backends[name].is_available()} "
                f"turns={s['turns']} cost_usd={float(s.get('total_cost_usd') or 0.0):.4f} "
                f"input_tokens={s.get('total_input_tokens', 0)} "
                f"output_tokens={s.get('total_output_tokens', 0)}"
            )
        history_path = os.path.join(self.base_dir, "savant_history.txt")
        if os.path.isfile(history_path):
            with open(history_path, "r", encoding="utf-8", errors="replace") as fh:
                history = fh.read()
            lines.append("")
            lines.append(history)
        return "\n".join(lines)

    def _run_savant(self, chat_id: int, message_id: Optional[int], question: str) -> None:
        """Run one Savant long-context pass off-thread and deliver full chunked reply."""
        lang = self.state.get_lang()
        placeholder_id = self.tg.send_html_or_plain(
            chat_id, t(lang, "savant_ack"), reply_to=message_id
        )
        done_evt = threading.Event()
        t0 = time.monotonic()

        def _progress_loop() -> None:
            while not done_evt.wait(20.0) and not self.stop_event.is_set():
                if placeholder_id is not None:
                    self.tg.send_chat_action(chat_id, "typing")
                    self.tg.edit_html_or_plain(
                        chat_id,
                        placeholder_id,
                        t(lang, "savant_progress", elapsed=int(time.monotonic() - t0)),
                    )

        prog_thread = threading.Thread(
            target=_progress_loop, name="grokhelm-savant-progress", daemon=True
        )
        prog_thread.start()
        try:
            history = self._savant_history_text()
            if question:
                history += f"\n\nOPERATOR QUESTION: {question}"
            timeout_s = int((self.config.get("savant") or {}).get("timeout_sec", DEFAULT_SAVANT_TIMEOUT_S))
            result, meta = summarize_history_detailed(history, timeout_s=timeout_s)
            header = t(
                lang,
                "savant_header",
                chars=len(history),
                elapsed=meta.get("elapsed_s", round(time.monotonic() - t0, 1)),
            )
            text = f"{header}\n\n{result}"
        except SavantRateLimitError as exc:
            retry_hint = f"（{exc.retry_after}）" if exc.retry_after and lang == "zh" else (f" (retry after {exc.retry_after})" if exc.retry_after else "")
            text = t(lang, "savant_rate_limited", retry_hint=retry_hint)
        except SavantTimeoutError:
            timeout_s = int((self.config.get("savant") or {}).get("timeout_sec", DEFAULT_SAVANT_TIMEOUT_S))
            text = t(lang, "savant_timeout", timeout=timeout_s)
        except Exception as exc:
            text = t(lang, "savant_failed", reason=mask_secret(str(exc), self._secrets)[:500])
        finally:
            done_evt.set()
            prog_thread.join(timeout=1.0)

        self.tg.deliver_with_retry(
            chat_id,
            placeholder_id,
            text,
            reply_to=message_id,
        )

    def handle_command(self, cmd: str, arg: str, chat_id: int, message_id: Optional[int] = None) -> None:
        cmd = cmd.lower().strip()
        lang = self.state.get_lang()
        active = self.state.get_active_backend()
        be = self.backends[active]

        if cmd == "start":
            self.tg.send_text(
                chat_id,
                t(lang, "already_paired", backend_full=BACKEND_META[active]["full"]),
                reply_markup=self.reply_keyboard(lang),
            )
            return

        if cmd == "help":
            self.tg.send_text(chat_id, t(lang, "help"), reply_markup=self.reply_keyboard(lang))
            return

        if cmd == "menu":
            text, markup = self._menu_content("root")
            self.tg.send_text(chat_id, text, reply_markup=markup)
            return

        if cmd == "status":
            self.tg.send_text(chat_id, self.format_status(), reply_markup=self.reply_keyboard(lang))
            return

        if cmd == "cost":
            self.tg.send_text(chat_id, self.format_cost())
            return

        if cmd == "lang":
            target_l = arg.strip().lower()
            if target_l not in ("zh", "en"):
                self.tg.send_text(chat_id, t(lang, "lang_usage"))
                return
            self.state.set_lang(target_l)
            self.tg.set_my_commands(get_bot_commands(target_l))
            self.tg.send_text(
                chat_id,
                t(target_l, "lang_switched"),
                reply_markup=self.reply_keyboard(target_l),
            )
            return

        if cmd == "backend":
            target = arg.strip().lower()
            if not target:
                self.tg.send_text(
                    chat_id,
                    t(lang, "backend_usage", active=active, choices="|".join(self.backends.keys())),
                    reply_markup=self.reply_keyboard(lang),
                )
                return
            self._switch_backend(chat_id, target)
            return

        if cmd == "new":
            self.state.clear_session(active)
            self.tg.send_text(chat_id, t(lang, "new_ok", backend=active))
            return

        if cmd == "stop":
            had = self._terminate_current_task()
            self.tg.send_text(chat_id, t(lang, "stopped_ok") if had else t(lang, "no_task"))
            return

        if cmd == "handback":
            sess = self.state.get_session_info(active)
            hb_cmd = be.handback_command(sess["session_id"], sess.get("cwd") or be.workdir)
            if not hb_cmd:
                self.tg.send_text(chat_id, t(lang, "handback_none", backend=active))
                return
            self.tg.send_text(
                chat_id,
                t(
                    lang,
                    "handback_ready",
                    label=BACKEND_META[active]["full"],
                    cwd=sess.get("cwd") or be.workdir or self.base_dir,
                    cmd=hb_cmd,
                ),
            )
            return

        if cmd == "lock":
            self.inactivity_lock.lock_now()
            self.state.set_lock_state(True)
            self.tg.send_text(chat_id, t(lang, "lock_ok"))
            return

        if cmd == "away":
            val = arg.strip().lower()
            enable = val in ("on", "1", "true", "yes") if val else (not self.state.is_away())
            self.state.set_away(enable)
            self.tg.send_text(chat_id, t(lang, "away_on" if enable else "away_off"))
            return

        if cmd == "model":
            val = arg.strip()
            if not val:
                if hasattr(be, "list_models"):
                    rc, out = be.list_models()  # type: ignore[attr-defined]
                    if rc == 0 and out:
                        self.tg.send_text(chat_id, f"```text\n{out[:2000]}\n```")
                        return
                cur = self.state.get_session_info(active).get("model") or be.default_model or "default"
                self.tg.send_text(chat_id, f"Current model ({active}): `{cur}`")
                return
            new_val = None if val.lower() in ("default", "clear", "none") else val
            self.state.set_session_field(active, "model", new_val)
            self.tg.send_text(chat_id, f"✅ `{active}` model → `{new_val or 'default'}`")
            return

        if cmd == "effort":
            val = arg.strip().lower()
            if val not in ("low", "medium", "high", "xhigh", "max", "default"):
                cur = self.state.get_session_info(active).get("effort") or "default"
                self.tg.send_text(chat_id, f"Effort ({active}): `{cur}`. Usage: `/effort low|medium|high|xhigh|max|default`")
                return
            self.state.set_session_field(active, "effort", None if val == "default" else val)
            self.tg.send_text(chat_id, f"✅ `{active}` effort → `{val}`")
            return

        if cmd == "mode":
            val = arg.strip()
            allowed = ("default", "plan", "acceptEdits", "auto", "dontAsk", "bypassPermissions")
            if val not in allowed:
                cur = self.state.get_session_info(active).get("mode") or "default"
                self.tg.send_text(chat_id, f"Mode ({active}): `{cur}`. Usage: `/mode {'|'.join(allowed)}`")
                return
            self.state.set_session_field(active, "mode", None if val == "default" else val)
            self.tg.send_text(chat_id, f"✅ `{active}` mode → `{val}`")
            return

        if cmd == "cwd":
            raw_p = arg.strip()
            if not raw_p:
                cur = self.state.get_session_info(active).get("cwd") or be.workdir or self.base_dir
                self.tg.send_text(chat_id, f"CWD ({active}): `{cur}`")
                return
            try:
                resolved = sandbox_resolve_path(self.base_dir, raw_p, self.allowed_roots)
                if not os.path.isdir(resolved):
                    self.tg.send_text(chat_id, f"❌ Directory does not exist: `{resolved}`")
                    return
                self.state.set_session_field(active, "cwd", resolved)
                self.tg.send_text(chat_id, f"✅ `{active}` CWD → `{resolved}`")
            except PermissionError as exc:
                self.tg.send_text(chat_id, t(lang, "get_denied", reason=str(exc)))
            return

        if cmd == "adddir":
            raw_p = arg.strip()
            if not raw_p:
                dirs = self.state.get_session_info(active).get("add_dirs") or []
                self.tg.send_text(chat_id, f"Extra dirs ({active}): `{dirs}`")
                return
            try:
                resolved = sandbox_resolve_path(self.base_dir, raw_p, self.allowed_roots)
                dirs = list(self.state.get_session_info(active).get("add_dirs") or [])
                if resolved not in dirs:
                    dirs.append(resolved)
                self.state.set_session_field(active, "add_dirs", dirs)
                self.tg.send_text(chat_id, f"✅ Added dir to `{active}`: `{resolved}`")
            except PermissionError as exc:
                self.tg.send_text(chat_id, t(lang, "get_denied", reason=str(exc)))
            return

        if cmd == "fork":
            self.state.set_session_field(active, "worktree", None)
            # Mark next invocation to pass --fork-session
            sess = self.state.get_session_info(active)
            if not sess["session_id"]:
                self.tg.send_text(chat_id, f"No active `{active}` session to fork yet.")
                return
            self.tg.send_text(chat_id, f"🌿 Next turn on `{active}` will fork from `{sess['session_id'][:8]}`.")
            self.state.set_session_field(active, "fork_next", True)
            return

        if cmd == "worktree":
            val = arg.strip() or f"gh-{int(time.time())}"
            self.state.set_session_field(active, "worktree", None if val == "off" else val)
            self.tg.send_text(chat_id, f"🌲 `{active}` worktree → `{val}`")
            return

        if cmd == "budget":
            try:
                val_f = float(arg.strip())
                self.state.set_session_field(active, "budget_usd", val_f if val_f > 0 else None)
                self.tg.send_text(chat_id, f"💵 `{active}` max-budget-usd → `${val_f:.2f}`")
            except ValueError:
                self.tg.send_text(chat_id, "Usage: `/budget <usd>` (0 to clear)")
            return

        if cmd == "turns":
            try:
                val_i = int(arg.strip())
                self.state.set_session_field(active, "max_turns", val_i if val_i > 0 else None)
                self.tg.send_text(chat_id, f"🔁 `{active}` max-turns → `{val_i}`")
            except ValueError:
                self.tg.send_text(chat_id, "Usage: `/turns <N>`")
            return

        if cmd == "web":
            val = arg.strip().lower()
            enabled = val not in ("off", "0", "false", "no")
            self.state.set_session_field(active, "web_search", enabled)
            self.tg.send_text(chat_id, f"🌐 `{active}` web_search → `{enabled}`")
            return

        if cmd == "memory":
            val = arg.strip().lower()
            enabled = val not in ("off", "0", "false", "no")
            self.state.set_session_field(active, "memory", enabled)
            self.tg.send_text(chat_id, f"🧠 `{active}` memory → `{enabled}`")
            return

        if cmd == "sessions":
            if hasattr(be, "list_sessions"):
                rc, out = be.list_sessions()  # type: ignore[attr-defined]
                self.tg.send_text(chat_id, f"```text\n{(out or 'none')[:2500]}\n```")
            else:
                sess = self.state.get_session_info(active)
                self.tg.send_text(chat_id, f"`{active}` current sid: `{sess['session_id'] or 'none'}`")
            return

        if cmd == "resume":
            sid = arg.strip()
            if not sid:
                self.tg.send_text(chat_id, "Usage: `/resume <session_id>`")
                return
            self.state.record_turn_result(
                active,
                expected_epoch=int(self.state.get_session_info(active)["epoch"]),
                new_session_id=sid,
                increment_turns=False,
            )
            self.tg.send_text(chat_id, f"🔗 `{active}` session bound to `{sid[:12]}`")
            return

        if cmd == "doctor":
            if hasattr(be, "doctor"):
                rc, out = be.doctor()  # type: ignore[attr-defined]
                self.tg.send_text(chat_id, f"🩺 `{active}` doctor (rc={rc}):\n```text\n{(out or 'ok')[:2500]}\n```")
            else:
                self.tg.send_text(chat_id, f"🩺 `{active}` availability: `{be.availability_detail()}`")
            return

        if cmd == "raw":
            if not arg.strip():
                self.tg.send_text(chat_id, t(lang, "raw_usage"))
                return
            sess = self.state.get_session_info(active)
            self.work_queue.put(
                QueuedTask(
                    chat_id=chat_id,
                    reply_to=message_id,
                    prompt=arg.strip(),
                    kind="chat",
                    backend_name=active,
                    epoch=int(sess["epoch"]),
                )
            )
            return

        if cmd == "get":
            rel = arg.strip()
            if not rel:
                self.tg.send_text(chat_id, t(lang, "get_usage"))
                return
            cwd_base = self.state.get_session_info(active).get("cwd") or be.workdir or self.base_dir
            try:
                resolved = sandbox_resolve_path(cwd_base, rel, self.allowed_roots)
            except PermissionError as exc:
                self.tg.send_text(chat_id, t(lang, "get_denied", reason=str(exc)))
                return
            if not os.path.isfile(resolved):
                self.tg.send_text(chat_id, t(lang, "get_not_found", path=rel))
                return
            self.tg.send_document(chat_id, resolved, caption=t(lang, "get_sent", path=os.path.basename(resolved)))
            return

        if cmd == "ask":
            parts = arg.strip().split(None, 1)
            if len(parts) < 2 or parts[0].lower() not in self.backends:
                self.tg.send_text(chat_id, t(lang, "ask_usage"))
                return
            target = parts[0].lower()
            if not self.backends[target].is_available():
                self.tg.send_text(chat_id, t(lang, "backend_unavailable", label=target, status=self.backends[target].availability_detail()))
                return
            sess = self.state.get_session_info(target)
            self.work_queue.put(
                QueuedTask(
                    chat_id=chat_id,
                    reply_to=message_id,
                    prompt=parts[1],
                    kind="ask",
                    backend_name=target,
                    epoch=int(sess["epoch"]),
                )
            )
            return

        if cmd == "fan":
            raw = arg.strip()
            if not raw:
                self.tg.send_text(chat_id, t(lang, "fan_usage"))
                return
            avail = [n for n in BACKEND_ORDER if n in self.backends and self.backends[n].is_available()]
            parts = raw.split(None, 1)
            if len(parts) == 2 and all(x.strip().lower() in self.backends for x in parts[0].split(",")):
                targets = [x.strip().lower() for x in parts[0].split(",") if self.backends[x.strip().lower()].is_available()]
                prompt_text = parts[1]
            else:
                targets = avail
                prompt_text = raw
            if not targets:
                self.tg.send_text(chat_id, "No available backends for /fan.")
                return
            self.work_queue.put(
                QueuedTask(
                    chat_id=chat_id,
                    reply_to=message_id,
                    prompt=prompt_text,
                    kind="fan",
                    backend_name=active,
                    epoch=0,
                    targets=targets,
                )
            )
            return

        if cmd == "chain":
            parts = arg.strip().split(None, 1)
            if len(parts) < 2 or "->" not in parts[0]:
                self.tg.send_text(chat_id, t(lang, "chain_usage"))
                return
            route = [x.strip().lower() for x in parts[0].split("->") if x.strip()]
            if not route or any(r not in self.backends for r in route):
                self.tg.send_text(chat_id, t(lang, "chain_usage"))
                return
            self.work_queue.put(
                QueuedTask(
                    chat_id=chat_id,
                    reply_to=message_id,
                    prompt=parts[1],
                    kind="chain",
                    backend_name=route[0],
                    epoch=0,
                    targets=route,
                )
            )
            return

        if cmd == "savant":
            threading.Thread(
                target=self._run_savant,
                args=(chat_id, message_id, arg.strip()),
                name="grokhelm-savant",
                daemon=True,
            ).start()
            return

        self.tg.send_text(chat_id, t(lang, "unknown_cmd"))

    def _handle_callback(self, cb: Dict[str, Any]) -> None:
        cb_id = str(cb.get("id") or "")
        frm = cb.get("from") or {}
        msg = cb.get("message") or {}
        chat_id = (msg.get("chat") or {}).get("id")
        message_id = msg.get("message_id")
        data = str(cb.get("data") or "")
        owner_id = self.state.get_owner()

        if owner_id is None or frm.get("id") != owner_id or not isinstance(chat_id, int):
            self.tg.answer_callback_query(cb_id, "Owner only")
            return

        self.tg.answer_callback_query(cb_id)
        lang = self.state.get_lang()

        if data.startswith("m:"):
            page = data[2:]
            text, markup = self._menu_content(page)
            if isinstance(message_id, int):
                self.tg.edit_html_or_plain(chat_id, message_id, text, reply_markup=markup)
            return

        if data.startswith("be:"):
            self._switch_backend(chat_id, data[3:])
            return

        if data.startswith("ping:"):
            target = data[5:]
            if target in self.backends:
                meta = BACKEND_META[target]
                sess = self.state.get_session_info(target)
                self.work_queue.put(
                    QueuedTask(
                        chat_id=chat_id,
                        reply_to=message_id if isinstance(message_id, int) else None,
                        prompt=t(lang, "live_ping_prompt", label=meta["label"]),
                        kind="ping",
                        backend_name=target,
                        epoch=int(sess["epoch"]),
                        extra={"read_only": True},
                    )
                )
            return

        if data.startswith("eff:"):
            val = data[4:]
            active = self.state.get_active_backend()
            self.state.set_session_field(active, "effort", None if val == "default" else val)
            text, markup = self._menu_content("effort")
            if isinstance(message_id, int):
                self.tg.edit_html_or_plain(chat_id, message_id, text, reply_markup=markup)
            return

        if data.startswith("mode:"):
            val = data[5:]
            active = self.state.get_active_backend()
            self.state.set_session_field(active, "mode", None if val == "default" else val)
            text, markup = self._menu_content("mode")
            if isinstance(message_id, int):
                self.tg.edit_html_or_plain(chat_id, message_id, text, reply_markup=markup)
            return

        if data.startswith("lang:"):
            target_l = normalize_lang(data[5:])
            self.state.set_lang(target_l)
            self.tg.set_my_commands(get_bot_commands(target_l))
            text, markup = self._menu_content("lang")
            if isinstance(message_id, int):
                self.tg.edit_html_or_plain(chat_id, message_id, text, reply_markup=markup)
            self.tg.send_text(chat_id, t(target_l, "lang_switched"), reply_markup=self.reply_keyboard(target_l))
            return

        if data.startswith("bus:"):
            self.handle_command(data[4:], "", chat_id, message_id if isinstance(message_id, int) else None)
            return

        if data.startswith("vote:"):
            _, arena_id, winner = data.split(":", 2)
            self.tg.send_text(chat_id, f"🏆 Winner selected: **{BACKEND_META[winner]['full']}** (Arena `{arena_id}`)")
            return

        if data.startswith("synth:"):
            arena_id = data[6:]
            rec = self.bus.get_arena(arena_id)
            if not rec:
                self.tg.send_text(chat_id, f"Arena `{arena_id}` expired.")
                return
            active = self.state.get_active_backend()
            sess = self.state.get_session_info(active)
            bundle = "\n\n".join(
                f"--- {BACKEND_META[k]['full']} ---\n{v.text}" for k, v in rec.results.items()
            )
            synth_prompt = (
                f"Synthesize the strongest unified solution from these candidate answers to:\n"
                f"{rec.prompt}\n\n{bundle}"
            )
            self.work_queue.put(
                QueuedTask(
                    chat_id=chat_id,
                    reply_to=message_id if isinstance(message_id, int) else None,
                    prompt=synth_prompt,
                    kind="chat",
                    backend_name=active,
                    epoch=int(sess["epoch"]),
                )
            )

    def _handle_media(self, msg: Dict[str, Any], chat_id: int) -> bool:
        lang = self.state.get_lang()
        active = self.state.get_active_backend()
        meta = BACKEND_META[active]
        sess = self.state.get_session_info(active)
        caption = (msg.get("caption") or "").strip()
        mid = msg.get("message_id")

        photo = msg.get("photo")
        if isinstance(photo, list) and photo:
            file_id = str(photo[-1].get("file_id") or "")
            dest = self.media.fetch_file(self.tg, file_id, "img", "photo.jpg", ".jpg")
            self.tg.send_text(chat_id, t(lang, "photo_received", label=meta["label"]), reply_to=mid)
            self.work_queue.put(
                QueuedTask(
                    chat_id=chat_id,
                    reply_to=mid,
                    prompt=caption or "Inspect this image carefully and answer in detail.",
                    kind="chat",
                    backend_name=active,
                    epoch=int(sess["epoch"]),
                    attachments={"images": [dest]},
                )
            )
            return True

        doc = msg.get("document")
        if isinstance(doc, dict) and doc.get("file_id"):
            fname = str(doc.get("file_name") or "file.bin")
            fsize = int(doc.get("file_size") or 0)
            if fsize > self.media.max_bytes:
                self.tg.send_text(
                    chat_id,
                    t(
                        lang,
                        "file_too_big",
                        name=fname,
                        size_mb=round(fsize / 1048576, 1),
                        max_mb=self.media.max_bytes // 1048576,
                    ),
                )
                return True
            ext = os.path.splitext(fname)[1]
            dest = self.media.fetch_file(self.tg, str(doc["file_id"]), "doc", fname, ext)
            self.tg.send_text(chat_id, t(lang, "doc_received", name=fname, label=meta["label"]), reply_to=mid)
            self.work_queue.put(
                QueuedTask(
                    chat_id=chat_id,
                    reply_to=mid,
                    prompt=caption or f"Analyze the attached file `{fname}`.",
                    kind="chat",
                    backend_name=active,
                    epoch=int(sess["epoch"]),
                    attachments={"documents": [dest]},
                )
            )
            return True

        voice = msg.get("voice") or msg.get("audio")
        if isinstance(voice, dict) and voice.get("file_id"):
            self.tg.send_text(chat_id, t(lang, "voice_received"), reply_to=mid)
            dest = self.media.fetch_file(self.tg, str(voice["file_id"]), "voice", "voice.ogg", ".ogg")
            try:
                transcript = self.voice.transcribe(dest, lang_hint=lang)
            except Exception as exc:
                self.tg.send_text(chat_id, t(lang, "voice_failed", reason=str(exc)), reply_to=mid)
                return True
            self.tg.send_text(chat_id, t(lang, "voice_transcribed", text=transcript), reply_to=mid)
            self.work_queue.put(
                QueuedTask(
                    chat_id=chat_id,
                    reply_to=mid,
                    prompt=transcript,
                    kind="chat",
                    backend_name=active,
                    epoch=int(sess["epoch"]),
                )
            )
            return True

        return False

    def handle_update(self, upd: Dict[str, Any]) -> None:
        upd_id = upd.get("update_id")
        if isinstance(upd_id, int):
            self.state.update_offset(upd_id)

        if "callback_query" in upd:
            self._handle_callback(upd["callback_query"])
            return

        msg = upd.get("message") or {}
        chat_id = (msg.get("chat") or {}).get("id")
        if not isinstance(chat_id, int):
            return

        text = (msg.get("text") or "").strip()
        owner_id = self.state.get_owner()
        lang = self.state.get_lang()

        if owner_id is None:
            if self.pairing_code and text == f"/start {self.pairing_code}":
                self.state.set_owner(chat_id)
                self.inactivity_lock.touch()
                self.state.set_lock_state(False, self.inactivity_lock.last_activity_ts)
                self.log.info("paired with owner chat_id=%s", chat_id)
                active = self.state.get_active_backend()
                self.tg.send_text(
                    chat_id,
                    t(lang, "paired", backend_full=BACKEND_META[active]["full"]),
                    reply_to=msg.get("message_id"),
                    reply_markup=self.reply_keyboard(lang),
                )
            else:
                self.log.info("ignored unpaired message from chat_id=%s", chat_id)
            return

        if chat_id != owner_id:
            self.log.warning("rejected unauthorized chat_id=%s", chat_id)
            return

        # Inactivity & manual lock check
        if text.startswith("/unlock"):
            code = text[len("/unlock") :].strip()
            if self.inactivity_lock.unlock(code):
                self.state.set_lock_state(False, self.inactivity_lock.last_activity_ts)
                self.tg.send_text(chat_id, t(lang, "unlock_ok"), reply_markup=self.reply_keyboard(lang))
            else:
                self.tg.send_text(chat_id, t(lang, "unlock_fail"))
            return

        if self.inactivity_lock.check_locked():
            self.state.set_lock_state(True)
            self.tg.send_text(chat_id, t(lang, "locked_notice"))
            return

        self.inactivity_lock.touch()
        self.state.set_lock_state(False, self.inactivity_lock.last_activity_ts)

        # Reply keyboard button match
        btn = self._match_reply_button(text)
        if btn is not None:
            bkind, bval = btn
            if bkind == "backend":
                self._switch_backend(chat_id, bval)
            else:
                self.handle_command(bval, "", chat_id, msg.get("message_id"))
            return

        if text.startswith("/"):
            parts = text[1:].split(None, 1)
            cmd = parts[0].split("@")[0] if parts else ""
            arg = parts[1] if len(parts) > 1 else ""
            self.handle_command(cmd, arg, chat_id, msg.get("message_id"))
            return

        if self._handle_media(msg, chat_id):
            return

        if not text:
            self.tg.send_text(chat_id, t(lang, "unsupported_msg"), reply_to=msg.get("message_id"))
            return

        active = self.state.get_active_backend()
        sess = self.state.get_session_info(active)
        self.work_queue.put(
            QueuedTask(
                chat_id=chat_id,
                reply_to=msg.get("message_id"),
                prompt=text,
                kind="chat",
                backend_name=active,
                epoch=int(sess["epoch"]),
            )
        )

    def poll_once(self) -> int:
        offset = self.state.get_offset()
        next_offset = offset + 1 if offset > 0 else 0
        resp = self.tg.get_updates(offset=next_offset, timeout=self.poll_timeout)
        if not resp.get("ok"):
            raise RuntimeError(
                mask_secret(
                    f"getUpdates failed: {resp.get('description', 'unknown')}",
                    self._secrets,
                )
            )
        updates = resp.get("result") or []
        for upd in updates:
            try:
                self.handle_update(upd)
            except Exception as exc:
                self.log.exception("handle_update failed: %s", exc)
        return len(updates)

    def run_forever(self) -> None:
        self._lock_guard.acquire()
        self.start_background_threads()
        try:
            me = None
            for attempt in range(12):
                if self.stop_event.is_set():
                    return
                try:
                    me = self.tg.get_me()
                    break
                except Exception as exc:
                    self.log.warning("getMe attempt %d failed: %s", attempt + 1, exc)
                    self.stop_event.wait(5)
            if me is None or not me.get("ok"):
                raise RuntimeError("Telegram getMe failed; check bot_token and network/proxy")

            self.log.info(
                "GrokHelm ready: bot=%s helm=%s",
                (me.get("result") or {}).get("username", "unknown"),
                self.state.get_active_backend(),
            )
            self.tg.set_my_commands(get_bot_commands(self.state.get_lang()))

            err_rounds = 0
            while not self.stop_event.is_set():
                try:
                    self.poll_once()
                    if err_rounds > 0:
                        self.log.info("Telegram polling recovered after %d transient error(s)", err_rounds)
                    err_rounds = 0
                except Exception as exc:
                    err_rounds += 1
                    err_s = str(exc)
                    is_transient = any(
                        m in err_s.lower()
                        for m in ("ssl", "eof", "timed out", "timeout", "connection", "urlopen error")
                    )
                    if is_transient and err_rounds <= 2:
                        self.log.debug("transient poll glitch (%d): %s", err_rounds, err_s)
                    elif err_rounds == 3 or not is_transient or err_rounds % 10 == 0:
                        self.log.warning("poll error (%d): %s", err_rounds, err_s)
                    if err_rounds >= MAX_IDLE_POLL_ERRORS:
                        raise RuntimeError("Max consecutive poll errors reached") from exc
                    backoff = 0.5 if err_rounds == 1 else (1.5 if err_rounds == 2 else min(10.0, 2.0 + err_rounds))
                    self.stop_event.wait(backoff)
        finally:
            self.shutdown()
