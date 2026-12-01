import html
import json
import os
import re
import time
import urllib.error
import urllib.request
from decimal import Decimal, InvalidOperation

TOKEN = os.environ["BOT_TOKEN"]
RUN_SECONDS = int(os.getenv("RUN_SECONDS", "280"))
API = f"https://api.telegram.org/bot{TOKEN}"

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
    """Return reply HTML, or None if the message is not a +/- calculation."""
    text = text.translate(DASHES)
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    if not lines:
        return None
    if any(DATE_RE.match(l) for l in lines):
        return None
    if not all(LINE_RE.match(l) for l in lines):
        return None
    if "+" not in text and "-" not in text:
        return None

    rows, grand, term_count = [], Decimal(0), 0
    try:
        for line in lines:
            terms = TERM_RE.findall(line)
            total, shown = Decimal(0), []
            for i, (sign, num) in enumerate(terms):
                value = to_decimal(num)
                total += -value if sign == "-" else value
                if i == 0:
                    shown.append(f"{sign}{num}")
                else:
                    shown.append(f"{sign} {num}")
            term_count += len(terms)
            grand += total
            rows.append((" ".join(shown), total))
    except InvalidOperation:
        return None

    if term_count < 2:
        return None

    out = [f"{html.escape(expr)} = <b>{fmt(total)}</b>" for expr, total in rows]
    if len(rows) > 1:
        out.append(f"━━━━━━━━━━\n<b>Total: {fmt(grand)}</b>")
    return "\n".join(out)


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
    reply = calculate(text)
    if not reply:
        return
    api(
        "sendMessage",
        chat_id=msg["chat"]["id"],
        text=reply,
        parse_mode="HTML",
        reply_parameters={
            "message_id": msg["message_id"],
            "allow_sending_without_reply": True,
        },
    )


def main():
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
    if offset:  # confirm processed updates so they are not re-read next run
        api("getUpdates", offset=offset, timeout=0, limit=1)


if __name__ == "__main__":
    main()
