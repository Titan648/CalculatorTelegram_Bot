import base64
import hashlib
import html
import json
import os
import re
import subprocess
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation

from cryptography.fernet import Fernet, InvalidToken

TOKEN = os.environ["BOT_TOKEN"]
RUN_SECONDS = int(os.getenv("RUN_SECONDS", "280"))
TZ_HOURS = float(os.getenv("TZ_OFFSET_HOURS", "3"))  # 3 = UTC+3
API = f"https://api.telegram.org/bot{TOKEN}"

HISTORY_FILE = "history.enc"
MAX_PER_CHAT = 500
FERNET = Fernet(base64.urlsafe_b64encode(hashlib.sha256(TOKEN.encode()).digest()))
HISTORY = {}

NUM = r"\d[\d.,]*"
LINE_RE = re.compile(rf"^\s*(?:[+-]\s*)?{NUM}(?:\s*[+-]\s*{NUM})*\s*$")
TERM_RE = re.compile(rf"([+-]?)\s*({NUM})")
DATE_RE = re.compile(r"^\d{4}-\d{1,2}-\d{1,2}$|^\d{1,2}-\d{1,2}-\d{4}$")
DASHES = {ord(c): "-" for c in "−–—"}
US_THOUSANDS = re.compile(r"^\d{1,3}(,\d{3})+(\.\d+)?$")


# ---------- Telegram API ----------
def api(method, **params):
    data = json.dumps(params).encode()
    req = urllib.request.Request(
        f"{API}/{method}", data=data, headers={"Content-Type": "application/json"}
    )
    try:
        with urllib.request.urlopen(req, timeout=params.get("timeout", 0) + 15) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        try:
            body = json.loads(e.read())
        except Exception:
            body = {}
        print(f"[{method}] HTTP {e.code}: {body.get('description', '')}")
        if e.code == 429:
            time.sleep(body.get("parameters", {}).get("retry_after", 3))
        return {"ok": False}
    except Exception as e:
        print(f"[{method}] error: {type(e).__name__}")
        return {"ok": False}


def send(chat_id, text, reply_to=None):
    params = {"chat_id": chat_id, "text": text, "parse_mode": "HTML"}
    if reply_to:
        params["reply_parameters"] = {
            "message_id": reply_to,
            "allow_sending_without_reply": True,
        }
    return api("sendMessage", **params)


# ---------- History storage (encrypted file committed to the repo) ----------
def load_history():
    try:
        with open(HISTORY_FILE, "rb") as f:
            return json.loads(FERNET.decrypt(f.read()))
    except FileNotFoundError:
        return {}
    except (InvalidToken, ValueError):
        print("History file unreadable, starting fresh.")
        return {}


def git_push():
    if not os.getenv("GITHUB_ACTIONS"):
        return
    steps = [
        ["git", "config", "user.name", "calculator-bot"],
        ["git", "config", "user.email", "calculator-bot@users.noreply.github.com"],
        ["git", "add", HISTORY_FILE],
        ["git", "commit", "-m", "update history", "-q"],
        ["git", "pull", "--rebase", "-q"],
        ["git", "push", "-q"],
    ]
    for cmd in steps:
        r = subprocess.run(cmd, capture_output=True, text=True)
        if r.returncode != 0 and cmd[1] not in ("commit",):
            print("git step failed:", cmd[1], r.stderr.strip()[:200])
            return


def save_history():
    with open(HISTORY_FILE, "wb") as f:
        f.write(FERNET.encrypt(json.dumps(HISTORY).encode()))
    git_push()


# ---------- Calculator ----------
def to_decimal(s):
    s = s.rstrip(".,")
    if US_THOUSANDS.match(s):
        s = s.replace(",", "")
    else:
        s = s.replace(",", ".")
    return Decimal(s)


def fmt(d):
    s = format(d, "f")
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    if s in ("", "-0"):
        s = "0"
    sign = "-" if s.startswith("-") else ""
    s = s.lstrip("-")
    ip, _, fp = s.partition(".")
    ip = f"{int(ip):,}".replace(",", " ")
    return sign + ip + ("." + fp if fp else "")


def calculate(text):
    """Return (reply_html, (expression, result)) or (None, None)."""
    text = text.translate(DASHES)
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    if not lines:
        return None, None
    if any(DATE_RE.match(l) for l in lines):
        return None, None
    if not all(LINE_RE.match(l) for l in lines):
        return None, None
    if "+" not in text and "-" not in text:
        return None, None

    rows, grand, term_count = [], Decimal(0), 0
    try:
        for line in lines:
            terms = TERM_RE.findall(line)
            total, shown = Decimal(0), []
            for i, (sign, num) in enumerate(terms):
                value = to_decimal(num)
                total += -value if sign == "-" else value
                shown.append(f"{sign}{num}" if i == 0 else f"{sign} {num}")
            term_count += len(terms)
            grand += total
            rows.append((" ".join(shown), total))
    except InvalidOperation:
        return None, None

    if term_count < 2:
        return None, None

    out = [f"{html.escape(expr)} = <b>{fmt(total)}</b>" for expr, total in rows]
    if len(rows) > 1:
        out.append(f"━━━━━━━━━━\n<b>Total: {fmt(grand)}</b>")
    summary = (" ; ".join(e for e, _ in rows), fmt(grand))
    return "\n".join(out), summary


# ---------- Commands ----------
def local_time(ts):
    dt = datetime.fromtimestamp(ts, timezone.utc) + timedelta(hours=TZ_HOURS)
    return dt.strftime("%d %b %H:%M")


def send_history(chat_id, count):
    items = HISTORY.get(str(chat_id), [])
    if not items:
        send(chat_id, "📜 No history yet.")
        return
    shown = items[-count:]
    header = f"📜 <b>History</b> (last {len(shown)} of {len(items)})\n"
    lines = [
        f"{local_time(it['t'])} · {html.escape(it['e'])} = <b>{html.escape(it['r'])}</b>"
        for it in shown
    ]
    chunk = header
    for line in lines:
        if len(chunk) + len(line) + 2 > 3900:
            send(chat_id, chunk)
            chunk = ""
        chunk += "\n" + line
    if chunk.strip():
        send(chat_id, chunk)


def handle_command(msg, text):
    chat_id = msg["chat"]["id"]
    parts = text.strip().split()
    cmd = parts[0].split("@")[0].lower()
    if cmd == "/history":
        count = 20
        if len(parts) > 1 and parts[1].isdigit():
            count = max(1, min(100, int(parts[1])))
        send_history(chat_id, count)
    elif cmd == "/clearhistory":
        HISTORY.pop(str(chat_id), None)
        save_history()
        send(chat_id, "🗑 History cleared.")


# ---------- Update handling ----------
def handle(update):
    msg = update.get("channel_post") or update.get("message")
    if not msg:
        return
    if (msg.get("from") or {}).get("is_bot"):
        return
    text = msg.get("text") or msg.get("caption")
    if not text:
        return
    if text.startswith("/"):
        handle_command(msg, text)
        return
    reply, summary = calculate(text)
    if not reply:
        return
    send(msg["chat"]["id"], reply, reply_to=msg["message_id"])
    key = str(msg["chat"]["id"])
    HISTORY.setdefault(key, []).append(
        {"t": msg["date"], "e": summary[0][:200], "r": summary[1]}
    )
    HISTORY[key] = HISTORY[key][-MAX_PER_CHAT:]
    save_history()


def main():
    global HISTORY
    HISTORY = load_history()
    api("deleteWebhook", drop_pending_updates=False)
    end = time.time() + RUN_SECONDS
    offset = None
    while time.time() < end:
        params = {
            "timeout": max(0, min(25, int(end - time.time()))),
            "allowed_updates": ["channel_post", "message"],
        }
        if offset:
            params["offset"] = offset
        res = api("getUpdates", **params)
        if not res.get("ok"):
            time.sleep(3)
            continue
        for u in res["result"]:
            offset = u["update_id"] + 1
            try:
                handle(u)
            except Exception as e:
                print("handle error:", type(e).__name__)
    if offset:
        api("getUpdates", offset=offset, timeout=0, limit=1)


if __name__ == "__main__":
    main()
