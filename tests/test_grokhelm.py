#!/usr/bin/env python3
"""Comprehensive unit and end-to-end simulation test suite for GrokHelm."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
from typing import Any, Dict, List, Optional

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from grokhelm.app import GrokHelmApp
from grokhelm.backends import (
    AntigravityBackend,
    ClaudeBackend,
    CodexBackend,
    GrokBackend,
)
from grokhelm.backends.base import parse_last_json
from grokhelm.backends.savant import (
    SavantRateLimitError,
    SavantTimeoutError,
    summarize_history,
)
from grokhelm.formatting import markdown_to_telegram_html, split_chunks_fence_aware
from grokhelm.media import VoiceTranscriber
from grokhelm.security import InactivityLock, SingletonLock, mask_secret, sandbox_resolve_path


FAKE_TEST_TOKEN = "123456:FAKE-TEST-TOKEN-NOT-A-REAL-SECRET"


class MockTransport:
    """In-memory Telegram transport supporting HTML 400 fallback testing and media I/O."""

    def __init__(self, fail_html: bool = False) -> None:
        self.fail_html = fail_html
        self.updates: List[Dict[str, Any]] = []
        self.calls: List[tuple[str, Dict[str, Any]]] = []
        self.sent_messages: List[Dict[str, Any]] = []
        self.edited_messages: List[Dict[str, Any]] = []
        self.uploaded_docs: List[Dict[str, Any]] = []
        self.commands_history: List[List[Dict[str, str]]] = []
        self.file_blobs: Dict[str, bytes] = {"photos/sample.jpg": b"FAKEJPEG", "voice/v.ogg": b"FAKEOGG", "docs/notes.txt": b"hello doc"}
        self._lock = threading.Lock()

    def push_message(
        self,
        chat_id: int,
        text: str = "",
        update_id: int = 1,
        message_id: int = 1,
        **extra_fields: Any,
    ) -> None:
        msg: Dict[str, Any] = {
            "message_id": message_id,
            "chat": {"id": chat_id, "type": "private"},
            "from": {"id": chat_id},
        }
        if text:
            msg["text"] = text
        msg.update(extra_fields)
        with self._lock:
            self.updates.append({"update_id": update_id, "message": msg})

    def push_callback(
        self, chat_id: int, data: str, update_id: int, message_id: int = 100, cb_id: str = "cb1"
    ) -> None:
        with self._lock:
            self.updates.append(
                {
                    "update_id": update_id,
                    "callback_query": {
                        "id": cb_id,
                        "from": {"id": chat_id},
                        "data": data,
                        "message": {"message_id": message_id, "chat": {"id": chat_id}},
                    },
                }
            )

    def call(
        self, method: str, payload: Dict[str, Any], timeout: int = 35
    ) -> Dict[str, Any]:
        with self._lock:
            self.calls.append((method, dict(payload)))
            if method == "getMe":
                return {"ok": True, "result": {"id": 1, "username": "grokhelm_test_bot"}}
            if method == "getUpdates":
                offset = int(payload.get("offset") or 0)
                batch = [u for u in self.updates if u["update_id"] >= offset]
                self.updates = [u for u in self.updates if u["update_id"] < offset]
                return {"ok": True, "result": batch}
            if method == "sendMessage":
                if self.fail_html and payload.get("parse_mode") == "HTML":
                    return {"ok": False, "error_code": 400, "description": "Bad Request: can't parse entities"}
                mid = len(self.sent_messages) + 100
                entry = dict(payload)
                entry["message_id"] = mid
                self.sent_messages.append(entry)
                return {"ok": True, "result": {"message_id": mid, "text": payload.get("text", "")}}
            if method == "editMessageText":
                if self.fail_html and payload.get("parse_mode") == "HTML":
                    return {"ok": False, "error_code": 400, "description": "Bad Request: can't parse entities"}
                entry = dict(payload)
                self.edited_messages.append(entry)
                return {"ok": True, "result": {"message_id": payload.get("message_id")}}
            if method == "setMyCommands":
                self.commands_history.append(list(payload.get("commands") or []))
                return {"ok": True, "result": True}
            if method == "getFile":
                fid = str(payload.get("file_id") or "")
                mapping = {
                    "f_photo": "photos/sample.jpg",
                    "f_voice": "voice/v.ogg",
                    "f_doc": "docs/notes.txt",
                }
                return {"ok": True, "result": {"file_path": mapping.get(fid, "docs/notes.txt")}}
            return {"ok": True, "result": True}

    def download(self, file_path: str, dest_path: str, max_bytes: int = 20_000_000) -> int:
        blob = self.file_blobs.get(file_path, b"BLOB")
        os.makedirs(os.path.dirname(os.path.abspath(dest_path)), exist_ok=True)
        with open(dest_path, "wb") as fh:
            fh.write(blob)
        return len(blob)

    def upload_document(
        self, chat_id: int, filepath: str, caption: Optional[str] = None
    ) -> Dict[str, Any]:
        with self._lock:
            self.uploaded_docs.append(
                {"chat_id": chat_id, "filepath": filepath, "caption": caption}
            )
        return {"ok": True, "result": {"message_id": 999}}


class StubVoice(VoiceTranscriber):
    def transcribe(self, audio_path: str, lang_hint: str = "zh") -> str:
        return "请用 Grok 检查这段权限代码"


class GrokHelmTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.base_dir = self.tmpdir.name

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def _write_mock_cli(self, name: str, script_body: str) -> str:
        path = os.path.join(self.base_dir, name)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(script_body)
        return path

    def _build_mock_app(
        self,
        fail_html: bool = False,
        chunk_size: int = 3800,
        single_grok_only: bool = False,
        inactivity_lock_sec: int = 0,
        slow_grok: bool = False,
        long_grok: bool = False,
        subdir: Optional[str] = None,
    ) -> tuple[GrokHelmApp, MockTransport]:
        app_dir = os.path.join(self.base_dir, subdir) if subdir else self.base_dir
        os.makedirs(app_dir, exist_ok=True)
        if slow_grok:
            grok_body = """import time
time.sleep(15)
print('{"type":"result","sessionId":"slow-never-save","result":"done"}')
"""
        elif long_grok:
            grok_body = """import json
lines = ["```python"] + [f"def fn_{i}(): return '{'x'*45}'" for i in range(95)] + ["```"]
print(json.dumps({"type":"result","sessionId":"grok-long-1","result":"\\n".join(lines),"total_cost_usd":0.02}))
"""
        else:
            grok_body = """import json, sys, uuid
args = sys.argv[1:]
sid = None
prompt = ""
ro = ("plan" in args)
i = 0
while i < len(args):
    if args[i] == "-r" and i + 1 < len(args):
        sid = args[i+1]; i += 2
    elif args[i] == "-p" and i + 1 < len(args):
        prompt = args[i+1]; i += 2
    else:
        i += 1
if not sid:
    sid = "grok-" + uuid.uuid4().hex[:8]
print(json.dumps({"type":"system","subtype":"init","session_id":sid,"model":"grok-4.7"}), flush=True)
print(json.dumps({"type":"assistant","message":{"content":[{"type":"thinking","thinking":"analyzing"}]}}), flush=True)
tag = "RO" if ro else "RW"
print(json.dumps({"type":"result","sessionId":sid,"result":f"grok[{tag}]({sid}):{prompt}","total_cost_usd":0.03,"usage":{"input_tokens":1200,"output_tokens":80}}), flush=True)
"""
        grok_py = self._write_mock_cli("m_grok.py", grok_body)

        claude_py = self._write_mock_cli(
            "m_claude.py",
            """import json, sys
args = sys.argv[1:]
sid = ""
prompt = ""
ro = ("plan" in args)
i = 0
while i < len(args):
    if args[i] in ("--session-id", "--resume") and i + 1 < len(args):
        sid = args[i+1]; i += 2
    elif args[i] == "-p" and i + 1 < len(args):
        prompt = args[i+1]; i += 2
    else:
        i += 1
tag = "RO" if ro else "RW"
print(json.dumps({"type":"system","subtype":"init","session_id":sid}), flush=True)
print(json.dumps({"type":"result","session_id":sid,"result":f"claude[{tag}]({sid}):{prompt}","total_cost_usd":0.04,"usage":{"input_tokens":800,"output_tokens":50}}), flush=True)
""",
        )

        codex_py = self._write_mock_cli(
            "m_codex.py",
            """import json, sys, uuid
args = sys.argv[1:]
ro = ("read-only" in args or 'sandbox_mode="read-only"' in args)
imgs = [args[i+1] for i in range(len(args)-1) if args[i] == "-i"]
sid = "codex-" + uuid.uuid4().hex[:8]
if "resume" in args:
    idx = args.index("resume")
    for a in args[idx+1:]:
        if a.startswith("codex-"):
            sid = a
            break
prompt = args[-1]
tag = "RO" if ro else "RW"
print(json.dumps({"type":"thread.started","thread_id":sid}), flush=True)
print(json.dumps({"type":"item.completed","item":{"id":"1","type":"agent_message","text":f"codex[{tag}]({sid},imgs={len(imgs)}):{prompt}"}}), flush=True)
print(json.dumps({"type":"turn.completed","usage":{"input_tokens":500,"output_tokens":40}}), flush=True)
""",
        )

        agy_py = self._write_mock_cli(
            "m_agy.py",
            """import json, sys, uuid
args = sys.argv[1:]
sid = None
prompt = ""
ro = ("plan" in args)
i = 0
while i < len(args):
    if args[i] == "-r" and i + 1 < len(args):
        sid = args[i+1]; i += 2
    elif args[i] == "-p" and i + 1 < len(args):
        prompt = args[i+1]; i += 2
    else:
        i += 1
if not sid:
    sid = "agy-" + uuid.uuid4().hex[:8]
tag = "RO" if ro else "RW"
print(json.dumps({"type":"result","session_id":sid,"result":f"agy[{tag}]({sid}):{prompt}"}), flush=True)
""",
        )

        backends: Dict[str, Any] = {
            "grok": GrokBackend({"command": grok_py, "command_prefix": [sys.executable], "timeout_sec": 15}),
        }
        if not single_grok_only:
            backends["claude"] = ClaudeBackend({"command": claude_py, "command_prefix": [sys.executable], "timeout_sec": 15})
            backends["codex"] = CodexBackend({"command": codex_py, "command_prefix": [sys.executable], "timeout_sec": 15})
            backends["antigravity"] = AntigravityBackend({"command": agy_py, "command_prefix": [sys.executable], "timeout_sec": 15})

        cfg = {
            "bot_token": FAKE_TEST_TOKEN,
            "pairing_code": "HELM-2026",
            "unlock_code": "9527",
            "inactivity_lock_sec": inactivity_lock_sec,
            "default_backend": "grok",
            "default_lang": "zh",
            "lock_port": 0,
            "chunk_size": chunk_size,
            "allowed_roots": [app_dir],
            "bus": {"chain_max_rounds": 2, "chain_max_budget_usd": 0.05},
        }
        transport = MockTransport(fail_html=fail_html)
        app = GrokHelmApp(
            cfg,
            base_dir=app_dir,
            transport=transport,
            backends=backends,
            voice_transcriber=StubVoice(),
        )
        return app, transport

    def test_parse_last_json_and_all_four_backend_schemas(self) -> None:
        noisy = 'warning line\n{"sessionId":"old"}\nrandom text\n{\n  "sessionId": "final-1",\n  "result": "ok"\n}\ntrailer'
        parsed = parse_last_json(noisy)
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed["sessionId"], "final-1")

        gb = GrokBackend({})
        gres = gb.parse_output('{"type":"error","message":"Not signed in"}\nError: auth', "", 1)
        self.assertTrue(gres.is_error)
        self.assertIn("Not signed in", gres.text)

        cb = ClaudeBackend({})
        _, claude_cmd, _ = cb.prepare_invocation("hi", session_id=None)
        self.assertIn("--verbose", claude_cmd)
        self.assertIn("stream-json", claude_cmd)

        cxb = CodexBackend({"disable_mcps": ["node_repl", "custom_mcp"], "approval_policy": "never"})
        _, cx_cmd1, _ = cxb.prepare_invocation("inspect", session_id=None, attachments={"images": ["a.png"]}, read_only=True)
        self.assertIn("-s", cx_cmd1)
        self.assertIn("read-only", cx_cmd1)
        self.assertIn("-i", cx_cmd1)
        self.assertIn("mcp_servers.node_repl.enabled=false", cx_cmd1)
        self.assertIn("mcp_servers.custom_mcp.enabled=false", cx_cmd1)
        self.assertIn('approval_policy="never"', cx_cmd1)
        _, cx_cmd2, _ = cxb.prepare_invocation("follow up", session_id="codex-111", read_only=True)
        self.assertIn("resume", cx_cmd2)
        self.assertNotIn("-s", cx_cmd2)
        self.assertIn('sandbox_mode="read-only"', cx_cmd2)
        self.assertIn("mcp_servers.node_repl.enabled=false", cx_cmd2)
        cx_out_with_warn = "\n".join([
            json.dumps({"type": "thread.started", "thread_id": "cx-warn-1"}),
            json.dumps({"type": "item.completed", "item": {"id": "0", "type": "error", "message": "Model metadata not found"}}),
            json.dumps({"type": "item.completed", "item": {"id": "1", "type": "agent_message", "text": "OK"}}),
            json.dumps({"type": "turn.completed", "usage": {"input_tokens": 100, "output_tokens": 2}}),
        ])
        cx_res = cxb.parse_output(cx_out_with_warn, "", 0)
        self.assertFalse(cx_res.is_error)
        self.assertEqual(cx_res.session_id, "cx-warn-1")
        self.assertEqual(cx_res.text, "OK")

        ab = AntigravityBackend({})
        ares = ab.parse_output('{"session_id":"agy-7","result":"agy-ok"}', "", 0)
        self.assertEqual(ares.session_id, "agy-7")
        self.assertEqual(ares.text, "agy-ok")

        # Real agy 1.5.18 stream-json payload captured from Lenovo
        agy_lines = [
            '{"event":"init","conversation_id":"76ae817f-ab62-4067-8e3b-89787569b6ae","init":{"cwd":"C:\\\\Users\\\\Lenovo","tools":[]}}',
            '{"event":"step_update","step_update":{"conversation_id":"76ae817f-ab62-4067-8e3b-89787569b6ae","step_index":0,"state":"DONE","step_type":"user_input"}}',
            '{"event":"step_update","step_update":{"conversation_id":"76ae817f-ab62-4067-8e3b-89787569b6ae","step_index":1,"state":"DONE","step_type":"system_message","duration_seconds":0}}',
            '{"event":"step_update","step_update":{"conversation_id":"76ae817f-ab62-4067-8e3b-89787569b6ae","step_index":2,"state":"ACTIVE","step_type":"agent_response","text_delta":"ACK"}}',
            '{"event":"step_update","step_update":{"conversation_id":"76ae817f-ab62-4067-8e3b-89787569b6ae","step_index":2,"state":"DONE","step_type":"agent_response","text_delta":"\\n","duration_seconds":8.5,"usage":{"input_tokens":23601,"output_tokens":29,"thinking_tokens":27}}}',
            '{"event":"result","result":{"conversation_id":"76ae817f-ab62-4067-8e3b-89787569b6ae","status":"SUCCESS","response":"ACK\\n","duration_seconds":10.9,"num_turns":1,"usage":{"input_tokens":23601,"output_tokens":29,"thinking_tokens":27,"cache_read_tokens":0,"total_tokens":23630}}}',
        ]
        stream_evts = []
        for ln in agy_lines:
            stream_evts.extend(ab.parse_stream_line(ln))
        self.assertTrue(any(e.kind == "init" and e.session_id == "76ae817f-ab62-4067-8e3b-89787569b6ae" for e in stream_evts))
        self.assertTrue(any(e.kind == "delta" and e.text == "ACK" for e in stream_evts))
        self.assertTrue(any(e.kind == "result" and e.text == "ACK\n" for e in stream_evts))

        agy_real = ab.parse_output("\n".join(agy_lines), "", 0)
        self.assertFalse(agy_real.is_error)
        self.assertEqual(agy_real.session_id, "76ae817f-ab62-4067-8e3b-89787569b6ae")
        self.assertEqual(agy_real.text, "ACK")
        self.assertEqual(agy_real.input_tokens, 23601)
        self.assertEqual(agy_real.output_tokens, 29)
        self.assertEqual(agy_real.reasoning_tokens, 27)

        # Grok retry stream event
        retry_evts = gb.parse_stream_line('{"type":"retry","subtype":"starting","session_id":"01a24f65","attempt":2}')
        self.assertEqual(len(retry_evts), 1)
        self.assertEqual(retry_evts[0].kind, "tool")
        self.assertIn("retry attempt 2", retry_evts[0].tool_name)

    def test_fence_aware_splitting_and_html_fallback(self) -> None:
        code = "```python\n" + "\n".join(f"val_{i} = {i}" for i in range(130)) + "\n```"
        chunks = split_chunks_fence_aware(code, chunk_size=350)
        self.assertGreater(len(chunks), 3)
        for ch in chunks:
            self.assertLessEqual(len(ch), 360)
            self.assertEqual(ch.count("```") % 2, 0, f"Unbalanced fence in chunk:\n{ch}")

        html_out = markdown_to_telegram_html("Check <tag> & **bold** `x<y`\n```py\na < b\n```")
        self.assertIn("&lt;tag&gt; &amp; <b>bold</b>", html_out)
        self.assertIn('<pre><code class="language-py">a &lt; b</code></pre>', html_out)

    def test_button_switching_callsigns_bilingual_and_zero_truncation(self) -> None:
        app, tr = self._build_mock_app(fail_html=True, chunk_size=500)
        app.start_background_threads()
        try:
            # Unpaired rejected
            tr.push_message(100, "hello", update_id=1, message_id=1)
            app.poll_once()
            self.assertEqual(len(tr.sent_messages), 0)

            # Pair
            tr.push_message(100, "/start HELM-2026", update_id=2, message_id=2)
            app.poll_once()
            self.assertEqual(app.state.get_owner(), 100)
            self.assertIn("reply_markup", tr.sent_messages[-1])

            # Tap each of the 4 persistent reply buttons & verify exact callsigns
            for btn_text, expected_callsign, be_name in [
                ("🟣 Claude", "🟣 Claude 收到！", "claude"),
                ("🟢 Codex", "🟢 Codex 收到！", "codex"),
                ("🌌 Antigravity", "🌌 Antigravity 收到！", "antigravity"),
                ("⚡ Grok", "⚡ Grok 收到！", "grok"),
            ]:
                before = len(tr.sent_messages)
                tr.push_message(100, btn_text, update_id=10 + before, message_id=10 + before)
                app.poll_once()
                self.assertEqual(app.state.get_active_backend(), be_name)
                joined = "\n".join(m["text"] for m in tr.sent_messages[before:])
                self.assertIn(expected_callsign, joined)

            # Language switch to English -> updates commands + reply keyboard + callsign
            tr.push_message(100, "/lang en", update_id=50, message_id=50)
            app.poll_once()
            self.assertEqual(app.state.get_lang(), "en")
            self.assertTrue(len(tr.commands_history) >= 1)
            self.assertEqual(tr.commands_history[-1][0]["description"], "Open interactive control panel")
            tr.push_message(100, "🟣 Claude", update_id=51, message_id=51)
            app.poll_once()
            self.assertIn("🟣 Claude standing by!", "\n".join(m["text"] for m in tr.sent_messages[-2:]))

        finally:
            app.shutdown()

        app_long, tr_long = self._build_mock_app(chunk_size=700, long_grok=True, subdir="long_app")
        app_long.start_background_threads()
        try:
            tr_long.push_message(100, "/start HELM-2026", update_id=1, message_id=1)
            tr_long.push_message(100, "write long python", update_id=2, message_id=2)
            app_long.poll_once()
            app_long.work_queue.join()
            # Chunk 0 edited placeholder, chunks 1..N sent as new messages
            self.assertGreaterEqual(len(tr_long.edited_messages), 1)
            self.assertGreater(len(tr_long.sent_messages), 4)
            all_text = "\n".join(
                [m["text"] for m in tr_long.edited_messages] + [m["text"] for m in tr_long.sent_messages]
            )
            self.assertIn("fn_0", all_text)
            self.assertIn("fn_94", all_text)
        finally:
            app_long.shutdown()

    def test_agent_bus_ask_fan_readonly_chain_cap_and_handback(self) -> None:
        app, tr = self._build_mock_app()
        app.start_background_threads()
        try:
            tr.push_message(100, "/start HELM-2026", update_id=1, message_id=1)
            app.poll_once()

            # 1. /ask queries codex without switching active_backend (still grok)
            tr.push_message(100, "/ask codex check algo", update_id=2, message_id=2)
            app.poll_once()
            app.work_queue.join()
            self.assertEqual(app.state.get_active_backend(), "grok")
            last_edit = tr.edited_messages[-1]["text"]
            self.assertIn("codex[RW]", last_edit)

            # 2. /fan forces read_only=True across all selected backends + adds vote buttons
            tr.push_message(100, "/fan grok,claude,codex design auth", update_id=3, message_id=3)
            app.poll_once()
            app.work_queue.join()
            fan_out = tr.edited_messages[-1]["text"]
            self.assertIn("grok[RO]", fan_out)
            self.assertIn("claude[RO]", fan_out)
            self.assertIn("codex[RO]", fan_out)
            self.assertIn("inline_keyboard", tr.edited_messages[-1].get("reply_markup", {}))

            # 3. /chain caps at max_rounds=2 and AgentBus enforces budget fuse
            tr.push_message(100, "/chain grok->claude->codex harden login", update_id=4, message_id=4)
            app.poll_once()
            app.work_queue.join()
            chain_out = tr.edited_messages[-1]["text"]
            self.assertIn("Stage 1", chain_out)
            self.assertIn("Stage 2", chain_out)
            self.assertNotIn("Stage 3", chain_out)

            hist, cost, halted = app.bus.run_chain(
                ["grok", "claude"], "check budget fuse", max_budget_usd=0.02
            )
            self.assertEqual(len(hist), 1)
            self.assertTrue(halted)
            self.assertGreaterEqual(cost, 0.03)

            # 4. /handback returns resume command after a normal turn
            tr.push_message(100, "hello grok", update_id=5, message_id=5)
            app.poll_once()
            app.work_queue.join()
            tr.push_message(100, "/handback", update_id=6, message_id=6)
            app.poll_once()
            self.assertIn("-r grok-", tr.sent_messages[-1]["text"])
        finally:
            app.shutdown()

    def test_multimodal_media_get_sandbox_and_security_locks(self) -> None:
        app, tr = self._build_mock_app(inactivity_lock_sec=60)
        app.start_background_threads()
        try:
            tr.push_message(100, "/start HELM-2026", update_id=1, message_id=1)
            app.poll_once()

            # Photo -> Codex -i attachment
            tr.push_message(100, "/backend codex", update_id=2, message_id=2)
            app.poll_once()
            tr.push_message(
                100,
                "",
                update_id=3,
                message_id=3,
                photo=[{"file_id": "f_photo"}],
                caption="find bug in screenshot",
            )
            app.poll_once()
            app.work_queue.join()
            self.assertIn("imgs=1", tr.edited_messages[-1]["text"])

            # Voice -> StubVoice transcription -> executed by Codex
            tr.push_message(100, "", update_id=4, message_id=4, voice={"file_id": "f_voice"})
            app.poll_once()
            app.work_queue.join()
            self.assertIn("请用 Grok 检查这段权限代码", "\n".join(m["text"] for m in tr.sent_messages))

            # /get sandboxed export & traversal block
            sample = os.path.join(self.base_dir, "report.txt")
            with open(sample, "w", encoding="utf-8") as fh:
                fh.write("ok")
            tr.push_message(100, "/get report.txt", update_id=5, message_id=5)
            tr.push_message(100, "/get ../../Windows/win.ini", update_id=6, message_id=6)
            app.poll_once()
            self.assertEqual(len(tr.uploaded_docs), 1)
            self.assertIn("拒绝访问", tr.sent_messages[-1]["text"])

            # /lock & /unlock
            tr.push_message(100, "/lock", update_id=7, message_id=7)
            app.poll_once()
            tr.push_message(100, "/status", update_id=8, message_id=8)
            app.poll_once()
            self.assertIn("已锁定", tr.sent_messages[-1]["text"])
            tr.push_message(100, "/unlock WRONG", update_id=9, message_id=9)
            app.poll_once()
            self.assertIn("错误", tr.sent_messages[-1]["text"])
            tr.push_message(100, "/unlock 9527", update_id=10, message_id=10)
            app.poll_once()
            self.assertIn("解锁成功", tr.sent_messages[-1]["text"])

            # Log redaction check
            app.log.warning("leaked token test: %s", FAKE_TEST_TOKEN)
            for h in app.log.handlers:
                h.flush()
            with open(app.log_path, "r", encoding="utf-8") as fh:
                self.assertNotIn(FAKE_TEST_TOKEN, fh.read())
        finally:
            app.shutdown()

    def test_stop_new_epoch_isolation_and_single_grok_quickstart(self) -> None:
        # 1. /stop kills running task and avoids stale session write
        app, tr = self._build_mock_app(slow_grok=True)
        app.start_background_threads()
        try:
            tr.push_message(100, "/start HELM-2026", update_id=1, message_id=1)
            tr.push_message(100, "long wait", update_id=2, message_id=2)
            app.poll_once()
            deadline = time.time() + 5
            while time.time() < deadline:
                with app._exec_lock:
                    if app._active_proc is not None:
                        break
                time.sleep(0.05)
            self.assertIsNotNone(app._active_proc)
            tr.push_message(100, "/stop", update_id=3, message_id=3)
            app.poll_once()
            app.work_queue.join()
            self.assertIsNone(app.state.get_session_info("grok")["session_id"])
            self.assertIn("已叫停", tr.sent_messages[-1]["text"])
        finally:
            app.shutdown()

        # 2. Single-Grok-only quickstart boots cleanly
        app_single, tr_single = self._build_mock_app(single_grok_only=True, subdir="single_grok")
        app_single.start_background_threads()
        try:
            tr_single.push_message(100, "/start HELM-2026", update_id=1, message_id=1)
            tr_single.push_message(100, "ping", update_id=2, message_id=2)
            app_single.poll_once()
            app_single.work_queue.join()
            self.assertIn("grok[RW]", tr_single.edited_messages[-1]["text"])
        finally:
            app_single.shutdown()

    def test_singleton_lock_and_inactivity_timer(self) -> None:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
        l1 = SingletonLock(port)
        l2 = SingletonLock(port)
        l1.acquire()
        try:
            with self.assertRaises(RuntimeError):
                l2.acquire()
        finally:
            l1.release()

        lock = InactivityLock(unlock_code="1234", inactivity_lock_sec=10, last_activity_ts=100.0)
        self.assertFalse(lock.check_locked(now=105.0))
        self.assertTrue(lock.check_locked(now=115.0))
        self.assertFalse(lock.unlock("0000"))
        self.assertTrue(lock.unlock("1234"))
        self.assertEqual(mask_secret(f"url/{FAKE_TEST_TOKEN}", [FAKE_TEST_TOKEN]), "url/***REDACTED***")
        with self.assertRaises(PermissionError):
            sandbox_resolve_path(self.base_dir, "../outside.txt", [self.base_dir])

    def test_grok_stream_thinking_retry_and_503_hint(self) -> None:
        gb = GrokBackend({})
        ev_think = gb.parse_stream_line(
            json.dumps({"type": "thinking", "subtype": "delta", "text": "Checking", "session_id": "s1"})
        )
        self.assertEqual(len(ev_think), 1)
        self.assertEqual(ev_think[0].kind, "thinking")
        self.assertEqual(ev_think[0].text, "Checking")
        self.assertEqual(ev_think[0].session_id, "s1")

        ev_retry2 = gb.parse_stream_line(json.dumps({"type": "retry", "attempt": 2, "session_id": "s1"}))
        self.assertEqual(ev_retry2[0].kind, "tool")
        self.assertEqual(ev_retry2[0].tool_name, "retry attempt 2")

        ev_retry4 = gb.parse_stream_line(json.dumps({"type": "retry", "attempt": 4, "session_id": "s1"}))
        self.assertEqual(ev_retry4[0].kind, "tool")
        self.assertIn("retry #4", ev_retry4[0].tool_name)
        self.assertIn("upstream busy", ev_retry4[0].tool_name)

        res = gb.parse_output(
            "",
            'Error: Internal error: {"message": "The model did not answer within 300s, the headless retry deadline.", "error_kind": "retry_deadline"}',
            1,
        )
        self.assertTrue(res.is_error)
        self.assertIn("xAI 上游 503/重试超时", res.text)
        self.assertIn("retry_deadline", res.error_message or "")

    def test_menu_panel_title_zh_en_and_savant_backend_and_e2e(self) -> None:
        # 1. Regression test: /menu rendering in both zh and en must not fail with duplicate 'lang'
        app, tr = self._build_mock_app(subdir="savant_test")
        app.start_background_threads()
        try:
            tr.push_message(100, "/start HELM-2026", update_id=1, message_id=1)
            tr.push_message(100, "/menu", update_id=2, message_id=2)
            tr.push_message(100, "/lang en", update_id=3, message_id=3)
            tr.push_message(100, "/menu", update_id=4, message_id=4)
            app.poll_once()
            menu_texts = [m["text"] for m in tr.sent_messages if "GrokHelm" in m["text"]]
            self.assertTrue(any("语言：ZH" in txt for txt in menu_texts))
            self.assertTrue(any("Lang: EN" in txt for txt in menu_texts))

            # 2. /savant E2E with >5000 char response verifies ack + multi-chunk zero-truncation delivery
            with open(os.path.join(app.base_dir, "savant_history.txt"), "w", encoding="utf-8") as fh:
                fh.write("# Test Ledger\n[2026-09-24 | Mercury] first\n[2026-12-16 | Grok Build CLI] last\n")

            long_summary = ("FIRST_MARKER_2026_09_24 " + ("Savant analysis line. " * 260) + " LAST_MARKER_2026_12_16")
            self.assertGreater(len(long_summary), 5000)

            with mock.patch(
                "grokhelm.app.summarize_history_detailed",
                return_value=(long_summary, {"elapsed_s": 12.3, "chars": 200, "model": "opencode/subq-savant-1.4-free"}),
            ):
                tr.sent_messages.clear()
                tr.edited_messages.clear()
                tr.push_message(100, "/savant", update_id=5, message_id=5)
                app.poll_once()
                deadline = time.time() + 5
                while time.time() < deadline:
                    combined = "".join(m["text"] for m in tr.edited_messages + tr.sent_messages)
                    if "LAST_MARKER_2026_12_16" in combined:
                        break
                    time.sleep(0.05)

            combined = "".join(m["text"] for m in tr.edited_messages + tr.sent_messages)
            self.assertIn("FIRST_MARKER_2026_09_24", combined)
            self.assertIn("LAST_MARKER_2026_12_16", combined)
            self.assertGreaterEqual(len(tr.sent_messages), 2)
        finally:
            app.shutdown()

        # 3. Direct unit tests for savant.py: JSON extraction, 429 rate-limit, timeout
        ok_proc = mock.Mock(
            returncode=0,
            stdout='{"part":{"type":"text","text":"Head 2026-09-24"}}\n{"part":{"type":"text","text":"Tail 2026-12-16"}}\n',
            stderr="",
        )
        with mock.patch("grokhelm.backends.savant.subprocess.run", return_value=ok_proc):
            out = summarize_history("test history")
        self.assertIn("Head 2026-09-24", out)
        self.assertIn("Tail 2026-12-16", out)

        rl_proc = mock.Mock(
            returncode=1,
            stdout="",
            stderr='{"error":"Free usage limit reached (429)", "retryAfter": "66m"}',
        )
        with mock.patch("grokhelm.backends.savant.subprocess.run", return_value=rl_proc):
            with self.assertRaises(SavantRateLimitError) as ctx:
                summarize_history("test history")
        self.assertEqual(ctx.exception.retry_after, "66m")

        with mock.patch(
            "grokhelm.backends.savant.subprocess.run",
            side_effect=subprocess.TimeoutExpired(cmd="opencode", timeout=10),
        ):
            with self.assertRaises(SavantTimeoutError):
                summarize_history("test history", timeout_s=10)


if __name__ == "__main__":
    unittest.main(verbosity=2)
