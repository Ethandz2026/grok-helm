# GrokHelm (`grok-helm`)

> **Grok-First Mobile Cockpit for Grok Build CLI, Claude Code, Codex CLI & Antigravity via Telegram**

[![CI](https://github.com/Ethandz2026/grok-helm/actions/workflows/ci.yml/badge.svg)](https://github.com/Ethandz2026/grok-helm/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-3.10%2B-blue)
![Dependencies](https://img.shields.io/badge/dependencies-zero%20stdlib%20core-brightgreen)
![License](https://img.shields.io/badge/license-MIT-green)

**English** | [简体中文](README_ZH.md)

**GrokHelm** turns Telegram into a button-first mobile command bridge for **Grok Build CLI** (`x.ai/cli`), while uniting **Claude Code**, **OpenAI Codex CLI**, and **Google Antigravity CLI (`agy`)** inside one isolated, zero-dependency Python runtime.

Instead of another fragile single-CLI text relay, GrokHelm gives you one persistent cockpit where **Grok takes the helm**, every engine keeps its own persistent session, tapping a button summons the active agent by callsign (`⚡ Grok standing by!`), and all four engines can collaborate in read-only arenas (`/fan`) or capped cross-review pipelines (`/chain`).

---

## Why GrokHelm?

- **Grok-First, Multi-Agent Ready**: Built first around `grok` (`stream-json`, `--reasoning-effort`, `--max-turns`, `--always-approve`, `grok models`, `grok usage`), while letting Claude, Codex, and Antigravity plug in cleanly as peers.
- **60-Second Single-Grok Quickstart**: Only have `grok` installed? GrokHelm boots cleanly with just one CLI and gracefully marks unconfigured engines as `⚪`.
- **Zero Mandatory Dependencies**: Pure Python 3.10+ standard library core (`urllib`, `subprocess`, `threading`, `json`, `socket`). No `pip install` hell.
- **Zero-Truncation Streaming**: Parses `stream-json` / JSONL live (`🧠 thinking` → `🔧 tool` → live preview), converts Markdown to Telegram **HTML** (`<pre><code>` with automatic plain-text fallback on 400), and splits >3800-char replies with **balanced fenced code blocks** (never drops trailing text!).
- **Agent Bus Orchestration**:
  - `/ask <agent> <prompt>` — Side-query another CLI without switching your main conversation.
  - `/fan [agents] <prompt>` — Parallel read-only arena (forces `read-only` / `plan` mode on every participant to prevent concurrent file-write races) with `[👍 Vote]` and `[🧬 Synthesize Best]` buttons.
  - `/chain <a->b> <task>` — Sequential cross-review pipeline (hard-capped at `max_rounds=2` and configurable USD budget fuse).
  - `/handback` — Print the exact local CLI command to resume the active session back on your desktop terminal.
- **Cross-Machine SSH Support**: Run Claude/Codex on your Windows/macOS workstation while seamlessly steering Grok on a remote Linux/macOS box via `ssh_target` (`shlex.quote` protected).

---

## Architecture

```text
          Telegram Mobile UI (Persistent Reply Keyboard + Inline Control Panel + Bilingual zh/en)
                                                   │
                 ┌─────────────────────────────────┼─────────────────────────────────┐
                 ▼                                 ▼                                 ▼
         Media & Sandbox                    AgentBus Engine                 Security & Telemetry
   Photos / Docs / Voice / /get         /ask · /fan (RO) · /chain       Pairing · Lock · Redact · Cost
                                         /handback · StateStore           SingletonLock · HTML Fallback
                 │
    ┌────────────┴────────────┬─────────────────────────┬─────────────────────────┐
    ▼                         ▼                         ▼                         ▼
GrokBackend              ClaudeBackend             CodexBackend           AntigravityBackend
(grok -p / -r)        (claude -p / --resume)   (codex exec / resume)         (agy -p / -r)
```

---

## Backend Support Matrix

| Engine | Adapter | Live CLI Status | Key Native Flags Wired |
| :--- | :--- | :--- | :--- |
| **Grok Build CLI** | `GrokBackend` | **Verified** (`grok 1.0.104`, `grok-4.7`) | `-p`, `-r`, `--output-format stream-json`, `--reasoning-effort`, `--max-turns`, `--always-approve`, `--fork-session`, `--worktree`, `models`/`usage`/`sessions`/`doctor` |
| **Claude Code** | `ClaudeBackend` | **Verified** (`claude 2.1.331`) | `-p`, `--session-id`, `--resume`, `--output-format stream-json --verbose`, `--effort`, `--permission-mode`, `--max-budget-usd`, `--fork-session`, `--worktree` |
| **OpenAI Codex CLI** | `CodexBackend` | **Verified** (`codex-cli 0.174`) | `exec --json`, `exec resume`, `-s read-only\|workspace-write`, `-i` native image attach, `-c model_reasoning_effort`, `-c approval_policy`, `-c mcp_servers.<name>.enabled=false`, `--worktree` |
| **Antigravity CLI** | `AntigravityBackend` | **Verified** (`agy 1.5.18`, 20 models) | `-p`, `-r`, `--output-format stream-json`, `--mode plan\|accept-edits\|auto`, `--effort`, `--sandbox`, `models` *(Windows requires local interactive session for OS keyring)* |

> *Honesty note: GrokHelm marks engines unavailable gracefully if not installed or unauthenticated on the host.*

---

## 60-Second Quickstart

```bash
git clone https://github.com/Ethandz2026/grok-helm.git
cd grok-helm

# Check which CLIs are detected locally
python grokhelm.py --check-env

# Interactive setup wizard (creates config.json from config.example.json)
python grokhelm.py --wizard

# Start GrokHelm (or pass -c path/to/config.json)
python grokhelm.py
```

In Telegram:
1. Send `/start <YOUR_PAIRING_CODE>` to claim ownership.
2. Tap **`⚡ Grok`**, **`🟣 Claude`**, **`🟢 Codex`**, or **`🌌 Antigravity`** on the bottom keyboard to switch engines with callsign confirmation.
3. Send text, photos, documents, or voice notes directly.

---

## 30-Second Demo Script (for Showcase / Video)

1. Tap **`⚡ Grok`** → Bot answers `⚡ Grok standing by!` → Ask a short architecture question (watch live thinking/streaming bubble update).
2. Tap **`🟣 Claude`** → Bot answers `🟣 Claude standing by!` → Ask it to draft an implementation (independent session).
3. Run `/fan grok,claude,codex Compare JWT vs opaque session tokens for mobile bridges` → Watch parallel read-only arena results arrive with `[👍 Grok]` `[👍 Claude]` `[🧬 Synthesize Best]`.
4. Run `/chain claude->grok Audit this auth helper for edge cases` → Watch Claude draft and Grok cross-review within the 2-round safety cap.
5. Run `/lang en` or `/lang zh` → Watch the entire UI and Telegram `/` menu hot-swap languages live.

---

## Long-Context Cluster Coordinator (`/savant` · SubQ Savant)

Built for **SubQ ContextMax** (`BuiltWithSavant`): while `/ask`, `/fan`, and `/chain` coordinate individual turns, **`/savant`** sends the entire multi-month cluster task ledger (`savant_history.txt`) **plus** live sanitized per-backend turn/token/spend telemetry to **SubQ Savant** (`opencode/subq-savant-1.4-free` via OpenCode CLI) in a **single full-context pass** — zero chunking, zero vector retrieval, zero rolling summarization.

- **Real Sanitized Ledger (No Synthetic Data)**: Generated via `scripts/export_full_ledger.py` (full card bodies; stricter PII/path/secret scrubbing with 0 audit hits; sensitive-topic cards excluded) and backed by live micro-tasks dispatched through all four backends (`grok`, `claude`, `codex`, `antigravity`). The full ledger file itself is gitignored and not published; a sanitized sample format is documented in the exporter.
  - Dataset: **2,473 chronological full-text entries** (`2026-09-24` to `2026-12-15`), **2,833,203 chars** (`savant_history.txt`, local only). Live Telegram demo on 2026-12-19 sent **2,833,680 chars** in total (ledger plus live telemetry) in one `/savant` pass.
- **How Savant Runs (`grokhelm/backends/savant.py`)**:
  - Invokes `opencode run --standalone --auto --format json -m opencode/subq-savant-1.4-free -f <ledger_file> <prompt>` with **`stdin=subprocess.DEVNULL`** (mandatory on non-interactive Windows/POSIX runs so HTTP 429 limits surface cleanly instead of hanging), UTF-8 output decoding, explicit `SavantRateLimitError` / `SavantTimeoutError` handling, 20s progress updates, and zero-truncation chunked Telegram delivery.
- **Verified Live End-to-End Run (2026-12-16)**:
  - Single-pass input: **2,833,203 chars / 1,547,651 input tokens** (2,473 full-text entries, one pass, no chunking)
  - Elapsed time: **163.2s** Savant inference
  - Output verification: **11,242-char** global audit (per-agent status, unfulfilled promises, reversed decisions, duplicated work, main blocker + next dispatch), accurately citing the earliest (`2026-09-24`) and latest (`2026-12-15`) entries.

---

## Testing & CI

```bash
# Run full unit & simulated update pipeline suite (9 tests, including mocked /savant & 429/timeout)
python -m unittest discover -s tests -v

# Run repository secret scan (must report 0 hits)
python scripts/scan_secrets.py

# Regenerate sanitized cluster ledger (read-only DB export + strict PII audit)
python scripts/export_sanitized_ledger.py

# Optional: verify live CLIs on your machine (or remote SSH node)
python tests/verify_live_backends.py --remote-grok user@host
```

MIT License — see [LICENSE](LICENSE).
