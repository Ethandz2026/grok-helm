# GrokHelm (`grok-helm`)

> **以 Grok 为主舵的 Telegram 移动多引擎指挥舱（支持 Grok Build CLI、Claude Code、Codex CLI 与 Antigravity CLI）**

[English](README.md) | **简体中文**

**GrokHelm** 把 Telegram 变成零门槛、按钮优先的多终端远程指挥舱：以 **Grok Build CLI (`x.ai/cli`)** 为核心主舵，同时原生接入 **Claude Code**、**OpenAI Codex CLI** 与 **Google Antigravity CLI (`agy`)**。纯 Python 3.10+ 标准库核心，零强制第三方依赖，开箱即用。

---

## 核心特性

1. **按钮优先＋呼号仪式感**：底部常驻快捷键盘 `[⚡ Grok] [🟣 Claude] [🟢 Codex] [🌌 Antigravity]` 与 `[🎛 控制台] [🆕 新会话] [📊 状态] [🛑 急停]`；点谁谁先回应 `⚡ Grok 收到！` / `🟣 Claude 收到！` / `🟢 Codex 收到！` / `🌌 Antigravity 收到！`。
2. **真流式不截断＋HTML 防丢消息**：实时解析 `stream-json` / JSONL（显示思考中/调用工具/实时文本预览）；默认使用 Telegram HTML 模式（失败自动降级纯文本），超 3800 字自动保持 Markdown 代码块闭合续发新气泡，彻底杜绝截断丢字。
3. **四后端独立会话隔离**：每个引擎各自持久化 `session_id`、模型、思考强度、权限模式、工作目录与费用统计；`/new` 仅重置当前引擎，`/stop` 通过 `epoch` 防止迟到任务回写。
4. **Agent Bus 多引擎协同**：
   - `/ask <引擎> <问题>`：不切主频道顺嘴问另一家；
   - `/fan [引擎列表] <问题>`：并发只读 PK（强制 `read-only` / `plan` 防写文件冲突）＋ `[👍 投票]` `[🧬 融合最佳方案]`；
   - `/chain <a->b> <任务>`：红蓝接力互审（硬限 2 轮＋费用熔断防烧钱）；
   - `/handback`：生成电脑终端恢复命令，手机战场一秒交回电脑。
5. **全链路中英双语 (`/lang zh|en`)**：文案、菜单、底部键盘与 Telegram `/` 命令提示实时热切换。
6. **多模态与原生 CLI 控制**：支持图片（Codex 原生 `-i`）、文档、语音转写（Whisper API 或本地 `faster-whisper`）及 `/get` 沙箱取文件；支持 `/model /effort /mode /cwd /adddir /fork /worktree /sessions /resume /cost /budget /turns /web /memory /doctor /raw`；支持跨机 `ssh_target` 调度。
7. **安全红线**：`config.json` 与代码分离，日志/回包全程正则是别脱敏，支持 `/lock`、`/unlock` 闲置自动锁与 `/away` 离座模式。

---

## 超长上下文全局统筹（`/savant` · SubQ Savant）

`/savant` 通过 OpenCode CLI（`opencode/subq-savant-1.4-free`）将四后端实时脱敏遥测（轮次、花费、Token）与完整跨月集群任务账本 `savant_history.txt` **一次性整本喂给 SubQ Savant**，不做分块、不做向量检索、不做滚动摘要：

- **真实脱敏账本**：由 [export_full_ledger.py](scripts/export_full_ledger.py)（复用 [export_sanitized_ledger.py](scripts/export_sanitized_ledger.py) 的脱敏与审计逻辑）从本地 SQLite 协作账本只读导出并严格脱敏（隐私与密钥扫描 **0 命中**，完整账本文件已加入 `.gitignore` 不公开）。
- **工程防坑实装**：[savant.py](grokhelm/backends/savant.py) 强制关闭 `stdin=subprocess.DEVNULL`（防 `opencode run` 静默挂死与吞掉 429 报错）、统一 UTF-8 解码、区分 `SavantRateLimitError`（429）与 `SavantTimeoutError`（默认 300s），并配合 Telegram 20s 进度刷新与零截断分段送达。
- **两次参赛实测记录（2026-12-19）**：
  - **Run 1（首发截图版）**：单次直读 **2.83M 字符**（`2,473` 条全文本条目）— [X 帖子](https://x.com/nyxtrekstudio/status/2134167449775862253)
  - **Run 2（主推 71s 视频演示版）**：**2,566 条**全文本条目（`2026-09-24` 至 `2026-12-19`），单次直读总计 **2,890,784 字符**（账本 `2,890,307` 字符 + 实时遥测），耗时 **358.5 秒**，英文 UI 全局审计报告 — [X 主帖](https://x.com/nyxtrekstudio/status/2134184705125716288) · [参数补充回复](https://x.com/nyxtrekstudio/status/2134186530059018256)

---

## 60 秒极速启动

```bash
python grokhelm.py --check-env   # 检查本机已安装的 CLI
python grokhelm.py --wizard      # 60 秒交互式生成 config.json
python grokhelm.py               # 启动指挥舱
```

运行测试与密钥扫描：
```bash
python -m unittest discover -s tests -v
python scripts/scan_secrets.py
```
