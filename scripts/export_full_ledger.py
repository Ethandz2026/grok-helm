#!/usr/bin/env python3
import json, os, re, sqlite3, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from export_sanitized_ledger import sanitize_text, audit_clean, detect_role

DB = os.environ.get("LEDGER_DB_PATH", os.path.expanduser("~/.bridge/bridge.db"))
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "savant_history_full.txt")

DROP_KEYWORDS = [
    "刘杉杉", "陆尊", "非正常户", "税务", "鼻炎", "抽烟", "戒烟", "尼古丁",
    "儿子", "爸爸", "父母", "家庭", "银行卡", "身份证", "护照",
]
EXTRA_REPLACEMENTS = [
    ("马科", "Partner"), ("姚磊", "Contact"), ("磊哥", "Contact"),
    ("乌什", "Worksite"), ("阿克苏", "Region"), ("杭州", "City"),
    ("华硕", "Workstation-D"), ("asus-n75", "Workstation-D"),
    ("giffgaff", "carrier"), ("Giffgaff", "carrier"),
    ("Lebara", "carrier"), ("WhatsApp", "messenger"), ("whatsapp", "messenger"),
]
RE_COMPANY = re.compile(r"[\u4e00-\u9fff]{2,20}(?:有限公司|科技有限公司|公司)")
RE_LONG_DIGITS = re.compile(r"(?<!\d)\d{8,}(?!\d)")
RE_QQ = re.compile(r"(?i)\bqq\s*[:：]?\s*\d{5,}")
RE_ADDR = re.compile(r"(?i)Room\s+\d+[^,]*,[^,]*,[^,]*")
RE_MONEY = re.compile(r"[¥￥]\s?[\d,]+(?:\.\d+)?|\$\s?[\d,]+(?:\.\d+)?")

def extra_scrub(txt):
    txt = RE_ADDR.sub("[address]", txt)
    txt = RE_QQ.sub("qq [redacted]", txt)
    txt = RE_COMPANY.sub("[company]", txt)
    txt = RE_MONEY.sub("[amount]", txt)
    for old, new in EXTRA_REPLACEMENTS:
        txt = txt.replace(old, new)
    txt = RE_LONG_DIGITS.sub("[number]", txt)
    return txt

def main():
    con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    rows = con.execute(
        "SELECT id, created_at, type, tags, content FROM contexts "
        "WHERE created_at LIKE '202%' AND length(content) >= 25 "
        "ORDER BY created_at ASC"
    ).fetchall()
    con.close()
    entries, dropped, raw = [], 0, 0
    for cid, created_at, ctype, tags, content in rows:
        raw += len(content or "")
        if any(k in (content or "") for k in DROP_KEYWORDS):
            dropped += 1
            continue
        role = detect_role(tags or "[]", content or "")
        cleaned = extra_scrub(sanitize_text(content or ""))
        cleaned = re.sub(r"^【[^】]{1,40}】\s*", "", cleaned).strip()
        if len(cleaned) < 10:
            continue
        entries.append(f"[{created_at[:10]} | {role} | {ctype}] {cleaned}")
    body = "\n".join(entries) + "\n"
    first, last = entries[0][1:11], entries[-1][1:11]
    def header(n):
        return (
            "# GROKHELM REAL SANITIZED MULTI-AGENT CLUSTER LEDGER - FULL TEXT (NON-SYNTHETIC)\n"
            "# Source: Real multi-agent coordination ledger, full card bodies, chronologically complete\n"
            f"# Coverage: {first} to {last} | Entries: {len(entries)} | Total Chars: {n}\n"
            "# Anonymization: personal names, emails, phones, IPs, paths, UUIDs, secrets, handles, amounts removed;\n"
            "#   codenames normalized to product roles; sensitive-topic cards excluded entirely.\n"
            "# Usage: Read head-to-tail in ONE pass via SubQ Savant (/savant); never split or chunked.\n\n"
        )
    h0 = header(len(body))
    full = header(len(h0) + len(body)) + body
    findings = audit_clean(full)
    banned = [k for k in DROP_KEYWORDS + ["马科", "姚磊", "杭州"] if k in full]
    print(json.dumps({
        "source_rows": len(rows), "raw_chars": raw,
        "dropped_sensitive": dropped, "entries": len(entries),
        "chars": len(full), "bytes_utf8": len(full.encode("utf-8")),
        "first": first, "last": last,
        "audit_hits": len(findings),
        "audit_preview": [f"{l}@L{ln}" for l, ln, v in findings[:10]],
        "banned_extra_present": banned,
    }, ensure_ascii=False))
    if findings or banned:
        return 2
    with open(OUT, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(full)
    print("WROTE", OUT)
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
