"""Multimodal media downloader and optional Whisper voice transcriber."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
import urllib.request
import uuid
from typing import Any, Dict, Optional

from grokhelm.telegram_client import MAX_DOWNLOAD_BYTES, TelegramClient


def safe_filename(prefix: str, raw_name: str, default_ext: str = "") -> str:
    cleaned = "".join(c for c in raw_name if c.isalnum() or c in (".", "-", "_"))
    if not cleaned:
        cleaned = f"file{default_ext}"
    if default_ext and "." not in cleaned:
        cleaned += default_ext
    return f"{prefix}-{int(time.time())}-{cleaned[-48:]}"


class MediaManager:
    """Handles inbound photo/document/voice staging inside <base_dir>/inbox."""

    def __init__(self, inbox_dir: str, max_bytes: int = MAX_DOWNLOAD_BYTES) -> None:
        self.inbox_dir = os.path.abspath(inbox_dir)
        self.max_bytes = int(max_bytes)
        os.makedirs(self.inbox_dir, exist_ok=True)

    def fetch_file(
        self, tg: TelegramClient, file_id: str, prefix: str, raw_name: str, default_ext: str = ""
    ) -> str:
        dest = os.path.join(self.inbox_dir, safe_filename(prefix, raw_name, default_ext))
        tg.download_file_id(file_id, dest, max_bytes=self.max_bytes)
        return dest


class VoiceTranscriber:
    """Zero-hard-dependency voice transcription supporting HTTP Whisper API or local whisper."""

    def __init__(self, config: Optional[Dict[str, Any]] = None) -> None:
        cfg = dict(config or {})
        self.mode: str = str(cfg.get("mode") or "auto").lower()  # auto | api | local | disabled
        self.api_url: str = str(
            cfg.get("api_url") or "https://api.openai.com/v1/audio/transcriptions"
        )
        self.api_key: str = str(cfg.get("api_key") or os.environ.get("OPENAI_API_KEY") or "").strip()
        self.model: str = str(cfg.get("model") or "whisper-1")
        self.local_model: str = str(cfg.get("local_model") or "base")
        self._fw_model: Any = None

    def transcribe(self, audio_path: str, lang_hint: str = "zh") -> str:
        if self.mode == "disabled":
            raise RuntimeError("voice transcription is disabled in config.json")

        if self.mode in ("api", "auto") and self.api_key:
            return self._transcribe_api(audio_path)

        if self.mode in ("local", "auto"):
            try:
                return self._transcribe_faster_whisper(audio_path, lang_hint)
            except ImportError:
                cli_res = self._transcribe_whisper_cli(audio_path, lang_hint)
                if cli_res is not None:
                    return cli_res
                if self.mode == "local":
                    raise RuntimeError(
                        "Neither faster-whisper Python package nor whisper CLI is installed"
                    )

        raise RuntimeError(
            "No voice transcription backend configured (set voice.api_key or install faster-whisper)"
        )

    def _transcribe_api(self, audio_path: str) -> str:
        boundary = f"----GrokHelmVoice{uuid.uuid4().hex}"
        filename = os.path.basename(audio_path)
        with open(audio_path, "rb") as fh:
            audio_bytes = fh.read()

        body = (
            (
                f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="model"\r\n\r\n{self.model}\r\n'
                f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="file"; filename="{filename}"\r\n'
                f"Content-Type: audio/ogg\r\n\r\n"
            ).encode("utf-8")
            + audio_bytes
            + f"\r\n--{boundary}--\r\n".encode("utf-8")
        )
        req = urllib.request.Request(
            self.api_url,
            data=body,
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": f"multipart/form-data; boundary={boundary}",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=60) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
        text = str(data.get("text") or "").strip()
        if not text:
            raise RuntimeError("empty transcript from API")
        return text

    def _transcribe_faster_whisper(self, audio_path: str, lang_hint: str) -> str:
        from faster_whisper import WhisperModel  # type: ignore

        if self._fw_model is None:
            self._fw_model = WhisperModel(self.local_model, device="cpu", compute_type="int8")
        segments, _ = self._fw_model.transcribe(audio_path, language=lang_hint, beam_size=1)
        text = "".join(s.text for s in segments).strip()
        if not text:
            raise RuntimeError("empty transcript")
        return text

    @staticmethod
    def _transcribe_whisper_cli(audio_path: str, lang_hint: str) -> Optional[str]:
        exe = shutil.which("whisper")
        if not exe:
            return None
        r = subprocess.run(
            [exe, audio_path, "--language", lang_hint, "--output_format", "txt"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=90,
            encoding="utf-8",
            errors="replace",
        )
        if r.returncode != 0:
            return None
        txt_path = os.path.splitext(audio_path)[0] + ".txt"
        if os.path.exists(txt_path):
            with open(txt_path, encoding="utf-8", errors="replace") as fh:
                return fh.read().strip()
        return (r.stdout or "").strip() or None
