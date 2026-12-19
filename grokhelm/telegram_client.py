"""Zero-dependency Telegram Bot API client with HTML fallback, backoff, and file I/O."""

from __future__ import annotations

import json
import logging
import mimetypes
import os
import ssl
import time
from typing import Any, Dict, List, Optional, Protocol
import urllib.error
import urllib.request
import uuid

from grokhelm.formatting import markdown_to_telegram_html, split_chunks_fence_aware
from grokhelm.security import mask_secret


DEFAULT_CHUNK_SIZE = 3800
MAX_DOWNLOAD_BYTES = 20 * 1024 * 1024


class TelegramTransport(Protocol):
    """Protocol for Telegram Bot API transport (real HTTPS or test double)."""

    def call(
        self, method: str, payload: Dict[str, Any], timeout: int = 35
    ) -> Dict[str, Any]:
        ...

    def download(self, file_path: str, dest_path: str, max_bytes: int = MAX_DOWNLOAD_BYTES) -> int:
        ...

    def upload_document(
        self, chat_id: int, filepath: str, caption: Optional[str] = None
    ) -> Dict[str, Any]:
        ...


class UrllibTelegramTransport:
    """Zero-dependency HTTPS transport with transient retry & backoff."""

    def __init__(
        self,
        token: str,
        api_base: str = "https://api.telegram.org",
        proxy_url: Optional[str] = None,
        max_retries: int = 4,
    ) -> None:
        self.token = token
        self.api_base = api_base.rstrip("/")
        self.proxy_url = proxy_url or None
        self.max_retries = max(0, int(max_retries))
        self.opener = self._build_opener(self.proxy_url)

    @staticmethod
    def _build_opener(proxy_url: Optional[str]) -> urllib.request.OpenerDirector:
        handlers: List[urllib.request.BaseHandler] = []
        if proxy_url:
            handlers.append(
                urllib.request.ProxyHandler({"http": proxy_url, "https": proxy_url})
            )
        return urllib.request.build_opener(*handlers)

    def _open(self, req: urllib.request.Request, timeout: int):
        return self.opener.open(req, timeout=timeout)

    def call(
        self, method: str, payload: Dict[str, Any], timeout: int = 35
    ) -> Dict[str, Any]:
        url = f"{self.api_base}/bot{self.token}/{method}"
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        last_exc: Optional[Exception] = None

        for attempt in range(self.max_retries + 1):
            req = urllib.request.Request(
                url,
                data=body,
                headers={
                    "Content-Type": "application/json; charset=utf-8",
                    "Connection": "close",
                },
                method="POST",
            )
            try:
                with self._open(req, timeout=timeout) as resp:
                    raw = resp.read().decode("utf-8", errors="replace")
                data = json.loads(raw)
                if (
                    not data.get("ok")
                    and data.get("error_code") == 429
                    and attempt < self.max_retries
                ):
                    wait_s = min(10.0, float((data.get("parameters") or {}).get("retry_after", 2)))
                    time.sleep(wait_s)
                    continue
                return data
            except urllib.error.HTTPError as exc:
                err_body = exc.read().decode("utf-8", errors="replace")
                if exc.code in (429, 500, 502, 503, 504) and attempt < self.max_retries:
                    time.sleep(min(6.0, 0.8 * (2**attempt)))
                    last_exc = exc
                    continue
                if exc.code == 400:
                    try:
                        return json.loads(err_body)
                    except Exception:
                        pass
                raise RuntimeError(
                    mask_secret(f"HTTP {exc.code} on {method}: {err_body[:300]}", [self.token])
                ) from exc
            except (ssl.SSLError, urllib.error.URLError, TimeoutError, OSError) as exc:
                last_exc = exc
                self.opener = self._build_opener(self.proxy_url)
                if attempt < self.max_retries and method != "getUpdates":
                    time.sleep(min(5.0, 0.8 * (2**attempt)))
                    continue
                raise RuntimeError(mask_secret(str(exc), [self.token])) from exc
            except Exception as exc:
                raise RuntimeError(mask_secret(str(exc), [self.token])) from exc

        raise RuntimeError(mask_secret(str(last_exc or "request failed"), [self.token]))

    def download(
        self, file_path: str, dest_path: str, max_bytes: int = MAX_DOWNLOAD_BYTES
    ) -> int:
        url = f"{self.api_base}/file/bot{self.token}/{file_path.lstrip('/')}"
        req = urllib.request.Request(url, method="GET")
        os.makedirs(os.path.dirname(os.path.abspath(dest_path)), exist_ok=True)
        size = 0
        try:
            with self._open(req, timeout=120) as resp, open(dest_path, "wb") as fh:
                while True:
                    chunk = resp.read(256 * 1024)
                    if not chunk:
                        break
                    size += len(chunk)
                    if size > max_bytes:
                        raise RuntimeError(f"File exceeds {max_bytes // (1024 * 1024)} MB limit")
                    fh.write(chunk)
        except Exception:
            if os.path.exists(dest_path):
                try:
                    os.remove(dest_path)
                except OSError:
                    pass
            raise
        return size

    def upload_document(
        self, chat_id: int, filepath: str, caption: Optional[str] = None
    ) -> Dict[str, Any]:
        boundary = f"----GrokHelmBoundary{uuid.uuid4().hex}"
        filename = os.path.basename(filepath)
        ctype = mimetypes.guess_type(filename)[0] or "application/octet-stream"

        parts: List[bytes] = []
        parts.append(
            (
                f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="chat_id"\r\n\r\n{chat_id}\r\n'
            ).encode("utf-8")
        )
        if caption:
            parts.append(
                (
                    f"--{boundary}\r\n"
                    f'Content-Disposition: form-data; name="caption"\r\n\r\n{caption}\r\n'
                ).encode("utf-8")
            )
        with open(filepath, "rb") as fh:
            file_bytes = fh.read()
        parts.append(
            (
                f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="document"; filename="{filename}"\r\n'
                f"Content-Type: {ctype}\r\n\r\n"
            ).encode("utf-8")
            + file_bytes
            + f"\r\n--{boundary}--\r\n".encode("utf-8")
        )
        body = b"".join(parts)
        url = f"{self.api_base}/bot{self.token}/sendDocument"
        req = urllib.request.Request(
            url,
            data=body,
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
            method="POST",
        )
        with self._open(req, timeout=120) as resp:
            return json.loads(resp.read().decode("utf-8", errors="replace"))


class TelegramClient:
    """High-level Telegram helper: HTML + plain-text fallback, zero-truncation delivery."""

    def __init__(
        self,
        transport: TelegramTransport,
        chunk_size: int = DEFAULT_CHUNK_SIZE,
        logger: Optional[logging.Logger] = None,
        secrets: Optional[List[str]] = None,
    ) -> None:
        self.transport = transport
        self.chunk_size = int(chunk_size)
        self.log = logger or logging.getLogger("grokhelm")
        self.secrets = list(secrets or [])

    def _safe(self, text: str) -> str:
        return mask_secret(text, self.secrets)

    def get_me(self) -> Dict[str, Any]:
        return self.transport.call("getMe", {}, timeout=15)

    def get_updates(self, offset: int, timeout: int) -> Dict[str, Any]:
        return self.transport.call(
            "getUpdates",
            {
                "offset": offset,
                "timeout": timeout,
                "allowed_updates": ["message", "callback_query"],
            },
            timeout=timeout + 12,
        )

    def set_my_commands(self, commands: List[Dict[str, str]]) -> None:
        try:
            self.transport.call("setMyCommands", {"commands": commands}, timeout=15)
        except Exception as exc:
            self.log.warning("setMyCommands failed: %s", self._safe(str(exc)))

    def send_chat_action(self, chat_id: int, action: str = "typing") -> None:
        try:
            self.transport.call(
                "sendChatAction", {"chat_id": chat_id, "action": action}, timeout=10
            )
        except Exception:
            pass

    def answer_callback_query(self, cb_id: str, text: Optional[str] = None) -> None:
        try:
            payload: Dict[str, Any] = {"callback_query_id": cb_id}
            if text:
                payload["text"] = text[:180]
            self.transport.call("answerCallbackQuery", payload, timeout=10)
        except Exception as exc:
            self.log.warning("answerCallbackQuery failed: %s", self._safe(str(exc)))

    def send_html_or_plain(
        self,
        chat_id: int,
        raw_md: str,
        reply_to: Optional[int] = None,
        reply_markup: Optional[Dict[str, Any]] = None,
    ) -> Optional[int]:
        """Send one Telegram-sized message as HTML, automatically falling back to plain text."""
        safe_md = self._safe(raw_md or "(empty)")
        html_text = markdown_to_telegram_html(safe_md)
        payload: Dict[str, Any] = {
            "chat_id": chat_id,
            "text": html_text,
            "parse_mode": "HTML",
        }
        if reply_to is not None:
            payload["reply_to_message_id"] = reply_to
        if reply_markup is not None:
            payload["reply_markup"] = reply_markup

        resp = self.transport.call("sendMessage", payload, timeout=20)
        if resp.get("ok"):
            return (resp.get("result") or {}).get("message_id")

        # Fallback to plain text if HTML failed (e.g. HTTP 400 parse error)
        plain_payload: Dict[str, Any] = {"chat_id": chat_id, "text": safe_md}
        if reply_to is not None:
            plain_payload["reply_to_message_id"] = reply_to
        if reply_markup is not None:
            plain_payload["reply_markup"] = reply_markup
        resp2 = self.transport.call("sendMessage", plain_payload, timeout=20)
        if resp2.get("ok"):
            return (resp2.get("result") or {}).get("message_id")
        return None

    def edit_html_or_plain(
        self,
        chat_id: int,
        msg_id: int,
        raw_md: str,
        reply_markup: Optional[Dict[str, Any]] = None,
    ) -> bool:
        """Edit an existing message as HTML, falling back to plain text on 400."""
        safe_md = self._safe(raw_md or "(empty)")
        html_text = markdown_to_telegram_html(safe_md)
        payload: Dict[str, Any] = {
            "chat_id": chat_id,
            "message_id": msg_id,
            "text": html_text,
            "parse_mode": "HTML",
        }
        if reply_markup is not None:
            payload["reply_markup"] = reply_markup

        try:
            resp = self.transport.call("editMessageText", payload, timeout=20)
            if resp.get("ok"):
                return True
            desc = str(resp.get("description") or "").lower()
            if "message is not modified" in desc:
                return True
        except Exception as exc:
            self.log.debug("HTML edit error: %s", self._safe(str(exc)))

        plain_payload: Dict[str, Any] = {
            "chat_id": chat_id,
            "message_id": msg_id,
            "text": safe_md,
        }
        if reply_markup is not None:
            plain_payload["reply_markup"] = reply_markup
        try:
            resp2 = self.transport.call("editMessageText", plain_payload, timeout=20)
            return bool(resp2.get("ok")) or "message is not modified" in str(resp2.get("description") or "").lower()
        except Exception as exc:
            self.log.warning("editMessageText fallback failed: %s", self._safe(str(exc)))
            return False

    def send_text(
        self,
        chat_id: int,
        raw_md: str,
        reply_to: Optional[int] = None,
        reply_markup: Optional[Dict[str, Any]] = None,
    ) -> Optional[int]:
        """Send multi-chunk markdown safely without ever truncating."""
        chunks = split_chunks_fence_aware(self._safe(raw_md), self.chunk_size)
        last_id: Optional[int] = None
        for idx, chunk in enumerate(chunks):
            markup = reply_markup if idx == len(chunks) - 1 else None
            rto = reply_to if idx == 0 else None
            msg_id = self.send_html_or_plain(
                chat_id, chunk, reply_to=rto, reply_markup=markup
            )
            if msg_id is not None:
                last_id = msg_id
        return last_id

    def deliver_with_retry(
        self,
        chat_id: int,
        placeholder_msg_id: Optional[int],
        raw_md: str,
        reply_to: Optional[int] = None,
        reply_markup: Optional[Dict[str, Any]] = None,
    ) -> Optional[int]:
        """Deliver final reply, falling back to background retries on transient network failure."""
        try:
            return self.deliver_final_reply(
                chat_id,
                placeholder_msg_id,
                raw_md,
                reply_to=reply_to,
                reply_markup=reply_markup,
            )
        except Exception as exc:
            self.log.warning("initial reply delivery failed (%s); queuing retry", self._safe(str(exc)))
            import threading

            def _retry_bg() -> None:
                for delay in (3.0, 6.0, 12.0):
                    time.sleep(delay)
                    try:
                        self.deliver_final_reply(
                            chat_id,
                            None,
                            raw_md,
                            reply_to=reply_to,
                            reply_markup=reply_markup,
                        )
                        self.log.info("queued reply delivery succeeded")
                        return
                    except Exception as retry_exc:
                        self.log.warning("queued reply retry failed: %s", self._safe(str(retry_exc)))

            threading.Thread(target=_retry_bg, name="grokhelm-reply-retry", daemon=True).start()
            return None

    def deliver_final_reply(
        self,
        chat_id: int,
        placeholder_msg_id: Optional[int],
        raw_md: str,
        reply_to: Optional[int] = None,
        reply_markup: Optional[Dict[str, Any]] = None,
    ) -> Optional[int]:
        """Edit placeholder with chunk 0, and send remaining chunks as follow-ups (zero truncation!)."""
        chunks = split_chunks_fence_aware(self._safe(raw_md), self.chunk_size)
        last_id: Optional[int] = placeholder_msg_id

        if placeholder_msg_id is not None:
            first_markup = reply_markup if len(chunks) == 1 else None
            edited = self.edit_html_or_plain(
                chat_id, placeholder_msg_id, chunks[0], reply_markup=first_markup
            )
            start_idx = 1 if edited else 0
        else:
            start_idx = 0

        for idx in range(start_idx, len(chunks)):
            markup = reply_markup if idx == len(chunks) - 1 else None
            rto = reply_to if idx == 0 and start_idx == 0 else None
            msg_id = self.send_html_or_plain(
                chat_id, chunks[idx], reply_to=rto, reply_markup=markup
            )
            if msg_id is not None:
                last_id = msg_id
        return last_id

    def deliver_with_retry(
        self,
        chat_id: int,
        placeholder_msg_id: Optional[int],
        raw_md: str,
        reply_to: Optional[int] = None,
        reply_markup: Optional[Dict[str, Any]] = None,
    ) -> Optional[int]:
        """Deliver final reply, falling back to background retries on transient network failure."""
        try:
            return self.deliver_final_reply(
                chat_id,
                placeholder_msg_id,
                raw_md,
                reply_to=reply_to,
                reply_markup=reply_markup,
            )
        except Exception as exc:
            self.log.warning("initial reply delivery failed (%s); queuing retry", self._safe(str(exc)))
            import threading

            def _retry_bg() -> None:
                for delay in (3.0, 6.0, 12.0):
                    time.sleep(delay)
                    try:
                        self.deliver_final_reply(
                            chat_id,
                            None,
                            raw_md,
                            reply_to=reply_to,
                            reply_markup=reply_markup,
                        )
                        self.log.info("queued reply delivery succeeded")
                        return
                    except Exception as retry_exc:
                        self.log.warning("queued reply retry failed: %s", self._safe(str(retry_exc)))

            threading.Thread(target=_retry_bg, name="grokhelm-reply-retry", daemon=True).start()
            return None

    def download_file_id(
        self, file_id: str, dest_path: str, max_bytes: int = MAX_DOWNLOAD_BYTES
    ) -> int:
        info = self.transport.call("getFile", {"file_id": file_id}, timeout=20)
        if not info.get("ok"):
            raise RuntimeError(str(info.get("description") or "getFile failed"))
        fpath = str((info.get("result") or {}).get("file_path") or "")
        if not fpath:
            raise RuntimeError("empty file_path from Telegram getFile")
        return self.transport.download(fpath, dest_path, max_bytes=max_bytes)

    def send_document(
        self, chat_id: int, filepath: str, caption: Optional[str] = None
    ) -> Dict[str, Any]:
        return self.transport.upload_document(
            chat_id, filepath, caption=self._safe(caption) if caption else None
        )
