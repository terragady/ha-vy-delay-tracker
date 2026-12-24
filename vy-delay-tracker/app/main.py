import json
import os
import sqlite3
import threading
import time
import urllib.request
from datetime import date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import scan

DATA_DIR = Path(os.environ.get("DATA_DIR", "/data"))
STATIC_DIR = Path(__file__).parent / "static"
OPTIONS = json.loads((DATA_DIR / "options.json").read_text())
STATUSES = ("unclaimed", "submitted", "paid", "no_compensation", "ignored")
LOOKBACK_DAYS = 3
RETRY_SECONDS = 1800
_ingress_url = None

db = sqlite3.connect(DATA_DIR / "claims.db", check_same_thread=False)
db.row_factory = sqlite3.Row
db_lock = threading.RLock()
db.executescript(
    """
    CREATE TABLE IF NOT EXISTS claims (
        id INTEGER PRIMARY KEY,
        key TEXT UNIQUE NOT NULL,
        trip TEXT, from_name TEXT, from_nsr TEXT, to_name TEXT, to_nsr TEXT,
        line TEXT, operating_date TEXT, dep_local TEXT, dep_utc TEXT, arr_local TEXT,
        final_stop TEXT, kind TEXT, delay_minutes INTEGER, note TEXT,
        status TEXT NOT NULL DEFAULT 'unclaimed',
        case_number TEXT NOT NULL DEFAULT '',
        paid_nok REAL,
        notified INTEGER NOT NULL DEFAULT 0
    );
    CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
    """
)


def get_meta(key):
    row = db.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else None


def set_meta(key, value):
    with db_lock:
        db.execute("INSERT OR REPLACE INTO meta VALUES (?, ?)", (key, value))
        db.commit()


def add_months(day, months):
    month_index = day.month - 1 + months
    year, month = day.year + month_index // 12, month_index % 12 + 1
    last_day = (date(year + (month == 12), month % 12 + 1, 1) - timedelta(days=1)).day
    return date(year, month, min(day.day, last_day))


def supervisor_token():
    token = os.environ.get("SUPERVISOR_TOKEN") or os.environ.get("HASSIO_TOKEN")
    if token:
        return token
    s6_path = Path("/run/s6/container_environment/SUPERVISOR_TOKEN")
    if s6_path.exists():
        return s6_path.read_text().strip()
    return ""


def ingress_url():
    global _ingress_url
    if _ingress_url:
        return _ingress_url
    token = supervisor_token()
    if token:
        try:
            req = urllib.request.Request(
                "http://supervisor/addons/self/info",
                headers={"Authorization": f"Bearer {token}"},
            )
            with urllib.request.urlopen(req, timeout=10) as resp:
                slug = json.loads(resp.read()).get("data", {}).get("slug")
                if slug:
                    _ingress_url = f"/hassio/ingress/{slug}"
                    return _ingress_url
        except Exception:
            pass
    return "/hassio/ingress/local_vy_delay_tracker"


def notify(title, message):
    service = OPTIONS.get("notify_service", "").strip().removeprefix("notify.")
    if not service:
        return
    token = supervisor_token()
    if not token:
        raise RuntimeError("SUPERVISOR_TOKEN not available")
    url = ingress_url()
    body = {"title": title, "message": message, "data": {"url": url, "clickAction": url}}
    request = urllib.request.Request(
        f"http://supervisor/core/api/services/notify/{service}",
        json.dumps(body).encode(),
        {"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
    )
    urllib.request.urlopen(request, timeout=30).close()


def describe(claim):
    if claim["kind"] == "cancelled":
        suffix = "cancelled" + (f", next train {claim['delay_minutes']} min late" if claim["delay_minutes"] else "")
    else:
        suffix = f"{claim['delay_minutes']} min late"
    return f"{claim['trip']} {claim['operating_date']} {claim['dep_local']}: {suffix}"


def notify_new_claims():
    with db_lock:
        rows = db.execute("SELECT * FROM claims WHERE notified = 0 AND status = 'unclaimed'").fetchall()
    if not rows:
        return
    lines = [describe(r) for r in rows[:5]]
    if len(rows) > 5:
        lines.append(f"+ {len(rows) - 5} more in Vy Delays")
    message = "\n".join(lines)
    title = "Vy delay to claim" if len(rows) == 1 else f"{len(rows)} Vy delays to claim"
    notify(title, message)
    with db_lock:
        db.executemany("UPDATE claims SET notified = 1 WHERE id = ?", [(r["id"],) for r in rows])
        db.commit()


def run_scan():
    """Scans the last few finished days. Returns True if the most recent day was available."""
    yesterday = datetime.now(scan.OSLO).date() - timedelta(days=1)
    latest_available = False
    for offset in range(LOOKBACK_DAYS):
        day = yesterday - timedelta(days=offset)
        text = scan.fetch_day(day)
        if text is None:
            continue
        latest_available = latest_available or offset == 0
        journeys = scan.group_journeys(text)
        with db_lock:
            for trip in OPTIONS["trips"]:
                for claim in scan.find_qualifying(journeys, trip):
                    columns = ", ".join(claim)
                    marks = ", ".join(f":{k}" for k in claim)
                    db.execute(f"INSERT OR IGNORE INTO claims ({columns}) VALUES ({marks})", claim)
            db.commit()
    set_meta("last_scan", datetime.now(scan.OSLO).isoformat(timespec="minutes"))
    notify_new_claims()
    return latest_available


def scheduler():
    hour, minute = map(int, OPTIONS["scan_time"].split(":"))
    last_attempt = 0.0
    while True:
        now = datetime.now(scan.OSLO)
        due = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        today = now.date().isoformat()
        if now >= due and get_meta("last_scan_date") != today and time.time() - last_attempt > RETRY_SECONDS:
            last_attempt = time.time()
            try:
                if run_scan():
                    set_meta("last_scan_date", today)
            except Exception as err:
                print(f"Scan failed: {err}", flush=True)
        time.sleep(60)


def serialize(row):
    claim = dict(row)
    claim["claim_url"] = scan.claim_url(claim, OPTIONS.get("contact_name", ""), OPTIONS.get("contact_email", ""))
    claim["deadline"] = add_months(date.fromisoformat(claim["operating_date"]), 3).isoformat()
    return claim


def summary():
    price = OPTIONS["pass_price"]
    with db_lock:
        total_paid = db.execute("SELECT COALESCE(SUM(paid_nok), 0) FROM claims WHERE status = 'paid'").fetchone()[0]
    return {
        "pass_price": price,
        "per_claim": round(price / 60, 2),
        "cap_per_30_days": round(price / 2, 2),
        "total_paid": round(total_paid, 2),
        "last_scan": get_meta("last_scan"),
    }


class Handler(BaseHTTPRequestHandler):
    def reply(self, body, content_type="application/json", status=200):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        path = self.path.split("?")[0]
        if path in ("/", "/index.html"):
            self.reply((STATIC_DIR / "index.html").read_bytes(), "text/html; charset=utf-8")
        elif path == "/api/claims":
            with db_lock:
                rows = db.execute("SELECT * FROM claims ORDER BY operating_date DESC, dep_local DESC").fetchall()
            self.reply({"claims": [serialize(r) for r in rows], **summary()})
        else:
            self.reply({"error": "not found"}, status=404)

    def do_POST(self):
        path = self.path.split("?")[0]
        length = int(self.headers.get("Content-Length") or 0)
        payload = json.loads(self.rfile.read(length) or b"{}")
        if path == "/api/scan":
            try:
                run_scan()
            except Exception as err:
                return self.reply({"error": str(err)}, status=502)
            return self.reply({"ok": True})
        if path.startswith("/api/claims/"):
            status = payload.get("status")
            if status not in STATUSES:
                return self.reply({"error": "invalid status"}, status=400)
            paid = payload.get("paid_nok")
            if status == "no_compensation" or paid in (None, ""):
                paid_value = None
            else:
                try:
                    paid_value = float(paid)
                except (TypeError, ValueError):
                    return self.reply({"error": "invalid paid_nok"}, status=400)
            with db_lock:
                db.execute(
                    "UPDATE claims SET status = ?, case_number = ?, paid_nok = ? WHERE id = ?",
                    (status, str(payload.get("case_number", "")).strip(), paid_value,
                     int(path.rsplit("/", 1)[1])),
                )
                db.commit()
            return self.reply({"ok": True})
        self.reply({"error": "not found"}, status=404)

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    threading.Thread(target=scheduler, daemon=True).start()
    ThreadingHTTPServer(("0.0.0.0", 8099), Handler).serve_forever()
