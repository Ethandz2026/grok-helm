"""Bilingual (zh / en) localization, backend callsigns, and Telegram command menus."""

from __future__ import annotations

from typing import Any, Dict, List


BACKEND_ORDER: tuple[str, ...] = ("grok", "claude", "codex", "antigravity")

BACKEND_META: Dict[str, Dict[str, str]] = {
    "grok": {
        "icon": "⚡",
        "label": "Grok",
        "full": "Grok Build CLI",
        "callsign_zh": "⚡ Grok 收到！",
        "callsign_en": "⚡ Grok standing by!",
    },
    "claude": {
        "icon": "🟣",
        "label": "Claude",
        "full": "Claude Code",
        "callsign_zh": "🟣 Claude 收到！",
        "callsign_en": "🟣 Claude standing by!",
    },
    "codex": {
        "icon": "🟢",
        "label": "Codex",
        "full": "Codex CLI",
        "callsign_zh": "🟢 Codex 收到！",
        "callsign_en": "🟢 Codex standing by!",
    },
    "antigravity": {
        "icon": "🌌",
        "label": "Antigravity",
        "full": "Antigravity CLI",
        "callsign_zh": "🌌 Antigravity 收到！",
        "callsign_en": "🌌 Antigravity standing by!",
    },
}

STRINGS: Dict[str, Dict[str, str]] = {
    "zh": {
        "paired": "✅ 配对成功！欢迎登上 **GrokHelm** 指挥台。\n当前主舵后端：{backend_full}\n直接点底部按钮切引擎，或发消息直接开工。",
        "already_paired": "✅ 已认主。当前激活后端：{backend_full}。\n点底部按钮切换，或发送 /help 查看全部命令。",
        "ack_running": "{icon} {label} 收到，正在执行…",
        "thinking_status": "{icon} {label} 思考中 ({elapsed}s)…",
        "tool_status": "{icon} {label} 正在调用 `{tool}` ({elapsed}s)…",
        "stream_prefix": "{icon} **{label}**（生成中 {elapsed}s）\n\n{preview}",
        "switched_callsign": "{callsign}\n当前会话：{session_hint}\n可用 `/ask` 顺嘴问别家，或点下方按钮实测点名。",
        "session_existing": "已有会话 `{sid}`（{turns} 轮）",
        "session_fresh": "全新会话（下条消息新建）",
        "backend_unavailable": "⚪ {label} 当前在本机未检测到可用 CLI 或未启用（状态：{status}）。\n你仍可查看状态或配置 `ssh_target` 远程调度。",
        "backend_unknown": "❌ 未知后端 `{name}`。可选：{choices}",
        "backend_usage": "当前后端：`{active}`。用法：`/backend <{choices}>`",
        "new_ok": "🆕 已清空 `{backend}` 的会话，下条消息将开启新上下文。（其余后端会话完整保留）",
        "stopped_ok": "🛑 已叫停当前正在运行的任务，旧结果不会回写会话。",
        "no_task": "当前没有正在运行的任务。",
        "unknown_cmd": "未知命令，发送 /help 或点击 `[🎛 控制台]` 查看功能。",
        "locked_notice": "🔒 指挥台已锁定，请发送 `/unlock <口令>` 解锁后继续操作。",
        "lock_ok": "🔒 已手动锁定指挥台。发送 `/unlock <口令>` 解锁。",
        "unlock_ok": "🔓 解锁成功，欢迎回来。",
        "unlock_fail": "❌ 解锁口令错误。",
        "away_on": "🚶 离座模式已开启：非活跃超时锁与远程通知增强生效。",
        "away_off": "🏠 离座模式已关闭。",
        "lang_switched": "🌐 界面与底部命令菜单已切换为 **简体中文**。",
        "lang_usage": "当前语言：简体中文。用法：`/lang zh|en`",
        "unsupported_msg": "目前支持文本、命令、图片、文件与语音消息。",
        "voice_received": "🎙️ 收到语音，正在转写…",
        "voice_transcribed": "🎙️ 语音转写：{text}",
        "voice_failed": "⚠️ 语音转写失败：{reason}",
        "file_too_big": "📎 文件 `{name}`（{size_mb} MB）超过 {max_mb} MB 上限。",
        "photo_received": "🖼️ 收到图片，正在交给 {label} 分析…",
        "doc_received": "📎 收到文件 `{name}`，正在交给 {label} 处理…",
        "get_usage": "用法：`/get <相对路径>`（从当前工作区沙箱回传文件到手机）",
        "get_sent": "📤 已回传文件：`{path}`",
        "get_denied": "⛔ 拒绝访问：{reason}",
        "get_not_found": "❌ 文件不存在：`{path}`",
        "handback_none": "当前 `{backend}` 还没有可接力的会话 ID，先发一条消息再执行 `/handback`。",
        "handback_ready": "🖥️ **电脑终端热接力命令（{label}）**\n工作目录：`{cwd}`\n在电脑终端执行：\n```bash\n{cmd}\n```",
        "ask_usage": "用法：`/ask <grok|claude|codex|antigravity> <问题>`（不切换当前主后端）",
        "fan_usage": "用法：`/fan [grok,claude,...] <问题>`（默认只读并发 PK，不改本地文件）",
        "fan_header": "🏟️ **多引擎并发 PK（只读安全模式）**\n问题：{prompt}\n",
        "chain_usage": "用法：`/chain <a->b[->c]> <任务>`（例如 `/chain claude->grok 审查这段鉴权逻辑`，硬限 2 轮）",
        "chain_header": "⛓️ **多引擎接力流水线**（路线：`{route}` · 上限 {max_rounds} 轮 / `${max_budget:.2f}`）",
        "raw_usage": "用法：`/raw <原生斜杠命令或参数>`（例如 `/raw /compact`）",
        "panel_title": "🎛 **GrokHelm 指挥台**（当前主舵：{icon} {label} | 语言：{lang_disp}）",
        "savant_ack": "🧠 正在将四引擎真实脱敏账本一次性交给 SubQ Savant（全量上下文直读，无分块检索，请稍候…）",
        "savant_progress": "🧠 SubQ Savant 仍在通读全量账本（已耗时 {elapsed}s）…",
        "savant_header": "🧠 **SubQ Savant 全局统筹报告**（单次直读 {chars} 字符 · 耗时 {elapsed}s）",
        "savant_rate_limited": "⏳ SubQ Savant 免费通道触发限流（429），请稍后再试{retry_hint}。",
        "savant_timeout": "⏱️ SubQ Savant 单次直读超过 {timeout}s 上限，请稍后重试或精简问题。",
        "savant_failed": "⚠️ Savant 调用失败：{reason}",
        "live_ping_btn": "📡 实测点名",
        "live_ping_prompt": "简短点名应答：请只回复“{label} 在线就绪”。",
        "btn_panel": "🎛 控制台",
        "btn_new": "🆕 新会话",
        "btn_status": "📊 状态",
        "btn_stop": "🛑 急停",
        "btn_back": "⬅ 返回",
        "help": (
            "**GrokHelm 指挥台命令总览**\n\n"
            "**核心与切换**：点底部四巨头按钮或 `/backend <名>` · `/menu` · `/new` · `/status` · `/stop` · `/lang zh|en`\n"
            "**多引擎协同（Agent Bus）**：\n"
            "• `/ask <引擎> <问题>` — 顺嘴问一家，不切主频道\n"
            "• `/fan [引擎列表] <问题>` — 并发只读 PK + 投票融合\n"
            "• `/chain <a->b> <任务>` — 接力互审（硬限 2 轮防烧钱）\n"
            "• `/handback` — 生成电脑终端接管命令\n"
            "**原生 CLI 控制**：`/model` · `/effort` · `/mode` · `/cwd` · `/adddir` · `/fork` · `/worktree` · `/sessions` · `/resume` · `/cost` · `/budget` · `/turns` · `/web` · `/memory` · `/doctor` · `/raw <命令>`\n"
            "**文件与安全**：发图片/语音/文档直达后端 · `/get <路径>` 取文件 · `/lock` · `/unlock <码>` · `/away on|off`"
        ),
    },
    "en": {
        "paired": "✅ Paired! Welcome to **GrokHelm**.\nActive helm: {backend_full}\nTap a backend button below or send any prompt to begin.",
        "already_paired": "✅ Already paired. Active backend: {backend_full}.\nTap a button below or send /help.",
        "ack_running": "{icon} {label} received, working…",
        "thinking_status": "{icon} {label} thinking ({elapsed}s)…",
        "tool_status": "{icon} {label} running `{tool}` ({elapsed}s)…",
        "stream_prefix": "{icon} **{label}** ({elapsed}s)\n\n{preview}",
        "switched_callsign": "{callsign}\nSession: {session_hint}\nUse `/ask` for side queries, or tap below for a live ping.",
        "session_existing": "resuming `{sid}` ({turns} turns)",
        "session_fresh": "fresh session (created on next message)",
        "backend_unavailable": "⚪ {label} CLI is not detected or disabled on this host ({status}).\nYou can still inspect status or configure `ssh_target`.",
        "backend_unknown": "❌ Unknown backend `{name}`. Available: {choices}",
        "backend_usage": "Active backend: `{active}`. Usage: `/backend <{choices}>`",
        "new_ok": "🆕 Cleared `{backend}` session. Other backends remain untouched.",
        "stopped_ok": "🛑 Aborted current task. Stale output will not overwrite session state.",
        "no_task": "No active task is currently running.",
        "unknown_cmd": "Unknown command. Send /help or tap `[🎛 Panel]`.",
        "locked_notice": "🔒 Cockpit is locked. Send `/unlock <code>` to resume.",
        "lock_ok": "🔒 Cockpit locked. Send `/unlock <code>` to unlock.",
        "unlock_ok": "🔓 Unlocked. Welcome back.",
        "unlock_fail": "❌ Invalid unlock code.",
        "away_on": "🚶 Away mode ON: inactivity lock & remote alerting active.",
        "away_off": "🏠 Away mode OFF.",
        "lang_switched": "🌐 Interface and Telegram `/` command menu switched to **English**.",
        "lang_usage": "Current language: English. Usage: `/lang zh|en`",
        "unsupported_msg": "Supported inputs: text, commands, photos, documents, and voice notes.",
        "voice_received": "🎙️ Voice note received, transcribing…",
        "voice_transcribed": "🎙️ Transcript: {text}",
        "voice_failed": "⚠️ Voice transcription failed: {reason}",
        "file_too_big": "📎 `{name}` ({size_mb} MB) exceeds the {max_mb} MB limit.",
        "photo_received": "🖼️ Photo received, routing to {label}…",
        "doc_received": "📎 Document `{name}` received, routing to {label}…",
        "get_usage": "Usage: `/get <relative_path>` (fetch file from sandboxed workdir)",
        "get_sent": "📤 Sent file: `{path}`",
        "get_denied": "⛔ Access denied: {reason}",
        "get_not_found": "❌ File not found: `{path}`",
        "handback_none": "No active session ID for `{backend}` yet. Send a prompt first.",
        "handback_ready": "🖥️ **Desktop Terminal Handback ({label})**\nWorkdir: `{cwd}`\nRun locally:\n```bash\n{cmd}\n```",
        "ask_usage": "Usage: `/ask <grok|claude|codex|antigravity> <prompt>` (keeps active backend unchanged)",
        "fan_usage": "Usage: `/fan [grok,claude,...] <prompt>` (forced read-only parallel arena)",
        "fan_header": "🏟️ **Multi-Backend Arena (Read-Only Safe Mode)**\nPrompt: {prompt}\n",
        "chain_usage": "Usage: `/chain <a->b[->c]> <task>` (e.g. `/chain claude->grok review auth`, capped at 2 rounds)",
        "chain_header": "⛓️ **Agent Chain Pipeline** (`{route}` · cap {max_rounds} rounds / `${max_budget:.2f}`)",
        "raw_usage": "Usage: `/raw <native slash command or args>` (e.g. `/raw /compact`)",
        "panel_title": "🎛 **GrokHelm Control Panel** (Helm: {icon} {label} | Lang: {lang_disp})",
        "savant_ack": "🧠 Sending the full sanitized 4-agent ledger to SubQ Savant in one pass (no chunking/RAG, please wait…)",
        "savant_progress": "🧠 SubQ Savant reading full cluster ledger ({elapsed}s)…",
        "savant_header": "🧠 **SubQ Savant Global Coordinator Report** (single pass {chars} chars · {elapsed}s)",
        "savant_rate_limited": "⏳ SubQ Savant free lane is temporarily rate-limited (429){retry_hint}.",
        "savant_timeout": "⏱️ SubQ Savant timed out after {timeout}s; please retry later.",
        "savant_failed": "⚠️ Savant failed: {reason}",
        "live_ping_btn": "📡 Live Ping",
        "live_ping_prompt": "Brief roll-call check: reply only with '{label} online and ready'.",
        "btn_panel": "🎛 Panel",
        "btn_new": "🆕 New",
        "btn_status": "📊 Status",
        "btn_stop": "🛑 Stop",
        "btn_back": "⬅ Back",
        "help": (
            "**GrokHelm Command Reference**\n\n"
            "**Core & Switching**: Tap reply keyboard or `/backend <name>` · `/menu` · `/new` · `/status` · `/stop` · `/lang zh|en`\n"
            "**Agent Bus**:\n"
            "• `/ask <agent> <prompt>` — Side query without switching helm\n"
            "• `/fan [agents] <prompt>` — Parallel read-only PK + vote/merge\n"
            "• `/chain <a->b> <task>` — Sequential cross-review (max 2 rounds)\n"
            "• `/handback` — Print desktop CLI resume command\n"
            "**Native CLI Controls**: `/model` · `/effort` · `/mode` · `/cwd` · `/adddir` · `/fork` · `/worktree` · `/sessions` · `/resume` · `/cost` · `/budget` · `/turns` · `/web` · `/memory` · `/doctor` · `/raw <cmd>`\n"
            "**Media & Security**: Photos/Voice/Docs · `/get <path>` · `/lock` · `/unlock <code>` · `/away on|off`"
        ),
    },
}

BOT_COMMANDS: Dict[str, List[Dict[str, str]]] = {
    "zh": [
        {"command": "menu", "description": "打开交互式指挥面板"},
        {"command": "backend", "description": "切换后端 (grok/claude/codex/antigravity)"},
        {"command": "fan", "description": "多引擎只读并发 PK"},
        {"command": "chain", "description": "多引擎接力互审"},
        {"command": "ask", "description": "不切频道顺嘴问指定引擎"},
        {"command": "savant", "description": "SubQ Savant 全量账本单次统筹总结"},
        {"command": "new", "description": "仅重置当前后端会话"},
        {"command": "status", "description": "查看四后端状态与费用"},
        {"command": "stop", "description": "叫停当前任务"},
        {"command": "handback", "description": "生成电脑终端接力命令"},
        {"command": "lang", "description": "切换中/英文界面 (zh|en)"},
        {"command": "help", "description": "完整命令帮助"},
    ],
    "en": [
        {"command": "menu", "description": "Open interactive control panel"},
        {"command": "backend", "description": "Switch helm (grok/claude/codex/antigravity)"},
        {"command": "fan", "description": "Parallel read-only arena PK"},
        {"command": "chain", "description": "Sequential cross-review pipeline"},
        {"command": "ask", "description": "Side query to a specific agent"},
        {"command": "savant", "description": "Full-history SubQ Savant coordinator pass"},
        {"command": "new", "description": "Reset only active backend session"},
        {"command": "status", "description": "Show 4-backend status & spend"},
        {"command": "stop", "description": "Abort running task"},
        {"command": "handback", "description": "Get desktop terminal resume cmd"},
        {"command": "lang", "description": "Switch UI language (zh|en)"},
        {"command": "help", "description": "Show all commands"},
    ],
}


def normalize_lang(lang: str | None) -> str:
    val = (lang or "zh").strip().lower()
    if val in ("en", "eng", "english"):
        return "en"
    return "zh"


def t(lang: str, key: str, **kwargs: Any) -> str:
    norm = normalize_lang(lang)
    template = STRINGS.get(norm, STRINGS["zh"]).get(key) or STRINGS["zh"].get(key, key)
    try:
        return template.format(**kwargs)
    except Exception:
        return template


def get_bot_commands(lang: str) -> List[Dict[str, str]]:
    return list(BOT_COMMANDS.get(normalize_lang(lang), BOT_COMMANDS["zh"]))


def backend_callsign(name: str, lang: str) -> str:
    meta = BACKEND_META.get(name, {})
    key = "callsign_en" if normalize_lang(lang) == "en" else "callsign_zh"
    return meta.get(key, f"{name} ready!")
