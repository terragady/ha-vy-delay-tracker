import json
import math
import os
import re
import sqlite3
import threading
import time
import urllib.request
from datetime import date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import scan

DATA_DIR = Path(os.environ.get("DATA_DIR", "/data"))
STATIC_DIR = Path(__file__).parent / "static"
STATUSES = ("unclaimed", "submitted", "paid", "no_compensation", "ignored")
LOOKBACK_DAYS = 3
RETRY_SECONDS = 1800
MAX_BODY_BYTES = 1_048_576
INGRESS_HOSTS = {"172.30.32.2", "127.0.0.1", "::1"}
TIME_RE = re.compile(r"^([01][0-9]|2[0-3]):[0-5][0-9]$")
_ingress_url = None

db = sqlite3.connect(DATA_DIR / "claims.db", check_same_thread=False)
db.row_factory = sqlite3.Row
db_lock = threading.RLock()
scan_lock = threading.Lock()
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
    with db_lock:
        row = db.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else None


def set_meta(key, value):
    with db_lock:
        with db:
            db.execute("INSERT OR REPLACE INTO meta VALUES (?, ?)", (key, value))


def normalize_trip(trip):
    lines = [str(x).strip() for x in trip.get("lines", []) if str(x).strip()]
    from_name = str(trip.get("from_name", "")).strip()
    to_name = str(trip.get("to_name", "")).strip()
    name = str(trip.get("name", "")).strip() or f"{from_name} to {to_name}"
    return {
        "name": name,
        "from_name": from_name,
        "from_nsr": str(trip.get("from_nsr", "")).strip(),
        "to_name": to_name,
        "to_nsr": str(trip.get("to_nsr", "")).strip(),
        "lines": lines,
        "enabled": bool(trip.get("enabled", True)),
    }


def load_options_file():
    path = DATA_DIR / "options.json"
    raw = json.loads(path.read_text()) if path.exists() else {}
    return {
        "notify_service": str(raw.get("notify_service") or "").strip(),
        "scan_time": str(raw.get("scan_time") or "08:00").strip(),
        "pass_price": int(raw.get("pass_price") or 0),
        "contact_name": str(raw.get("contact_name") or "").strip(),
        "contact_email": str(raw.get("contact_email") or "").strip(),
        "bank_account": re.sub(r"[\s.]", "", str(raw.get("bank_account") or "")),
        "trips": [normalize_trip(t) for t in raw.get("trips", [])],
    }


def get_settings():
    saved = get_meta("settings")
    if saved:
        data = json.loads(saved)
        data.setdefault("bank_account", "")
        data["trips"] = [normalize_trip(t) for t in data.get("trips", [])]
        return data
    seeded = load_options_file()
    set_meta("settings", json.dumps(seeded))
    return seeded


def validate_settings(payload):
    scan_time = str(payload.get("scan_time") or "08:00").strip()
    if not TIME_RE.match(scan_time):
        raise ValueError("scan_time must be HH:MM")
    try:
        pass_price = int(payload.get("pass_price") or 0)
    except (TypeError, ValueError):
        raise ValueError("pass_price must be an integer")
    if pass_price < 0:
        raise ValueError("pass_price must be 0 or more")

    bank_account = re.sub(r"[\s.]", "", str(payload.get("bank_account") or ""))
    if bank_account and not re.fullmatch(r"\d{11}", bank_account):
        raise ValueError("Norwegian bank account must be 11 digits")

    trips = []
    for raw in payload.get("trips", []):
        trip = normalize_trip(raw)
        if not (trip["from_name"] and trip["from_nsr"] and trip["to_name"] and trip["to_nsr"]):
            raise ValueError(f"Incomplete route: {trip['name'] or 'unnamed'}")
        trips.append(trip)

    return {
        "notify_service": str(payload.get("notify_service") or "").strip(),
        "scan_time": scan_time,
        "pass_price": pass_price,
        "contact_name": str(payload.get("contact_name") or "").strip(),
        "contact_email": str(payload.get("contact_email") or "").strip(),
        "bank_account": bank_account,
        "trips": trips,
    }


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


def list_notify_services():
    token = supervisor_token()
    if not token:
        return []
    try:
        req = urllib.request.Request(
            "http://supervisor/core/api/services",
            headers={"Authorization": f"Bearer {token}"},
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            domains = json.loads(resp.read())
        for item in domains:
            if item.get("domain") == "notify":
                names = [f"notify.{k}" for k in item.get("services", {}) if k != "send_message"]
                return sorted(names, key=lambda n: (not n.startswith("notify.mobile_app_"), n))
    except Exception:
        pass
    return []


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
    service = get_settings().get("notify_service", "").strip().removeprefix("notify.")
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
        with db:
            db.executemany("UPDATE claims SET notified = 1 WHERE id = ?", [(r["id"],) for r in rows])


def run_scan():
    """Scans the last few finished days for enabled routes.
    Returns (latest_available, days_loaded, added_count)."""
    if not scan_lock.acquire(blocking=False):
        raise BlockingIOError("Scan already in progress")
    try:
        trips = [t for t in get_settings()["trips"] if t.get("enabled", True)]
        yesterday = datetime.now(scan.OSLO).date() - timedelta(days=1)
        latest_available = False
        days_loaded = 0
        added = 0
        if trips:
            for offset in range(LOOKBACK_DAYS):
                day = yesterday - timedelta(days=offset)
                text = scan.fetch_day(day)
                if text is None:
                    continue
                days_loaded += 1
                latest_available = latest_available or offset == 0
                journeys = scan.group_journeys(text)
                batch = []
                for trip in trips:
                    batch.extend(scan.find_qualifying(journeys, trip))
                if batch:
                    with db_lock:
                        with db:
                            for claim in batch:
                                columns = ", ".join(claim)
                                marks = ", ".join(f":{k}" for k in claim)
                                cur = db.execute(f"INSERT OR IGNORE INTO claims ({columns}) VALUES ({marks})", claim)
                                added += cur.rowcount
        set_meta("last_scan", datetime.now(scan.OSLO).isoformat(timespec="minutes"))
        notify_new_claims()
        return latest_available, days_loaded, added
    finally:
        scan_lock.release()


def scheduler():
    last_attempt = 0.0
    while True:
        hour, minute = map(int, get_settings()["scan_time"].split(":"))
        now = datetime.now(scan.OSLO)
        due = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        today = now.date().isoformat()
        if now >= due and get_meta("last_scan_date") != today and time.time() - last_attempt > RETRY_SECONDS:
            last_attempt = time.time()
            try:
                latest_ok, _, _ = run_scan()
                if latest_ok:
                    set_meta("last_scan_date", today)
            except BlockingIOError:
                pass
            except Exception as err:
                print(f"Scan failed: {err}", flush=True)
        time.sleep(60)


def serialize(row, settings):
    claim = dict(row)
    claim["claim_url"] = scan.claim_url(
        claim,
        settings.get("contact_name", ""),
        settings.get("contact_email", ""),
        settings.get("bank_account", ""),
    )
    claim["deadline"] = add_months(date.fromisoformat(claim["operating_date"]), 3).isoformat()
    return claim


def query_claims(params):
    settings = get_settings()
    status = params.get("status", ["all"])[0]
    line = params.get("line", [""])[0].strip()
    station = params.get("station", [""])[0].strip()
    try:
        page = max(1, int(params.get("page", ["1"])[0]))
        page_size = min(100, max(1, int(params.get("page_size", ["20"])[0])))
    except ValueError:
        page, page_size = 1, 20

    base_where, base_args = [], []
    if line:
        base_where.append("line = ?")
        base_args.append(line)
    if station:
        base_where.append("(from_name = ? OR to_name = ?)")
        base_args.extend([station, station])
    base_sql = (" WHERE " + " AND ".join(base_where)) if base_where else ""

    item_where = list(base_where)
    item_args = list(base_args)
    if status in STATUSES:
        item_where.append("status = ?")
        item_args.append(status)
    item_sql = (" WHERE " + " AND ".join(item_where)) if item_where else ""

    with db_lock:
        count_rows = db.execute(f"SELECT status, COUNT(*) AS n FROM claims{base_sql} GROUP BY status", base_args).fetchall()
        counts = {s: 0 for s in STATUSES}
        for r in count_rows:
            if r["status"] in counts:
                counts[r["status"]] = r["n"]
        counts["all"] = sum(counts.values())

        total = counts[status] if status in STATUSES else counts["all"]
        pages = max(1, math.ceil(total / page_size))
        page = min(page, pages)
        offset = (page - 1) * page_size

        rows = db.execute(
            f"SELECT * FROM claims{item_sql} ORDER BY operating_date DESC, dep_local DESC LIMIT ? OFFSET ?",
            [*item_args, page_size, offset],
        ).fetchall()

        all_lines = [r[0] for r in db.execute("SELECT DISTINCT line FROM claims ORDER BY line").fetchall() if r[0]]
        all_stations = [
            r[0]
            for r in db.execute(
                "SELECT DISTINCT from_name AS s FROM claims UNION SELECT DISTINCT to_name AS s FROM claims ORDER BY s"
            ).fetchall()
            if r[0]
        ]
        total_paid = db.execute("SELECT COALESCE(SUM(paid_nok), 0) FROM claims WHERE status = 'paid'").fetchone()[0]
        overall_rows = db.execute("SELECT status, COUNT(*) AS n FROM claims GROUP BY status").fetchall()
        overall = {s: 0 for s in STATUSES}
        for r in overall_rows:
            if r["status"] in overall:
                overall[r["status"]] = r["n"]

    price = settings["pass_price"]
    return {
        "claims": [serialize(r, settings) for r in rows],
        "total": total,
        "page": page,
        "page_size": page_size,
        "pages": pages,
        "counts": counts,
        "overall": overall,
        "filters": {"lines": all_lines, "stations": all_stations},
        "pass_price": price,
        "per_claim": round(price / 60, 2),
        "cap_per_30_days": round(price / 2, 2),
        "total_paid": round(total_paid, 2),
        "last_scan": get_meta("last_scan"),
    }


def compute_stats():
    settings = get_settings()
    with db_lock:
        rows = db.execute("SELECT * FROM claims ORDER BY operating_date DESC, dep_local DESC").fetchall()

    today = datetime.now(scan.OSLO).date()
    cur_month = today.strftime("%Y-%m")
    cur_week = today.isocalendar()[:2]
    cutoff_30 = (today - timedelta(days=29)).isoformat()

    counts = {s: 0 for s in STATUSES}
    total_paid = this_month_nok = this_week_nok = last_30_nok = 0.0
    cancelled = delayed = 0
    delay_vals = []
    worst = None
    months, weeks, lines = {}, {}, {}
    weekdays = [0] * 7

    for r in rows:
        st = r["status"]
        if st in counts:
            counts[st] += 1
        d = date.fromisoformat(r["operating_date"])
        weekdays[d.weekday()] += 1
        if r["kind"] == "cancelled":
            cancelled += 1
        else:
            delayed += 1

        dm = r["delay_minutes"]
        if dm is not None:
            delay_vals.append(dm)
            if worst is None or dm > worst["minutes"]:
                worst = {
                    "minutes": dm,
                    "line": r["line"],
                    "from_name": r["from_name"],
                    "to_name": r["to_name"],
                    "date": r["operating_date"],
                    "dep_local": r["dep_local"],
                    "kind": r["kind"],
                }

        paid_amt = float(r["paid_nok"]) if st == "paid" and r["paid_nok"] is not None else 0.0
        if st == "paid":
            total_paid += paid_amt
            if r["operating_date"].startswith(cur_month):
                this_month_nok += paid_amt
            if d.isocalendar()[:2] == cur_week:
                this_week_nok += paid_amt
            if r["operating_date"] >= cutoff_30:
                last_30_nok += paid_amt

        m_key = r["operating_date"][:7]
        m = months.setdefault(m_key, {"month": m_key, "total": 0, "paid_count": 0, "rejected_count": 0, "submitted_count": 0, "paid_nok": 0.0})
        m["total"] += 1
        if st == "paid":
            m["paid_count"] += 1
            m["paid_nok"] += paid_amt
        elif st == "no_compensation":
            m["rejected_count"] += 1
        elif st == "submitted":
            m["submitted_count"] += 1

        iso_y, iso_w, _ = d.isocalendar()
        w_key = f"{iso_y}-W{iso_w:02d}"
        mon = d - timedelta(days=d.weekday())
        sun = mon + timedelta(days=6)
        w = weeks.setdefault(
            w_key,
            {
                "week": w_key,
                "range": f"{mon.strftime('%d %b')} - {sun.strftime('%d %b')}",
                "total": 0,
                "paid_count": 0,
                "rejected_count": 0,
                "paid_nok": 0.0,
            },
        )
        w["total"] += 1
        if st == "paid":
            w["paid_count"] += 1
            w["paid_nok"] += paid_amt
        elif st == "no_compensation":
            w["rejected_count"] += 1

        ln = lines.setdefault(
            r["line"] or "?",
            {"line": r["line"] or "?", "total": 0, "cancelled": 0, "delayed": 0, "delays": [], "paid_count": 0, "rejected_count": 0, "paid_nok": 0.0},
        )
        ln["total"] += 1
        ln["cancelled" if r["kind"] == "cancelled" else "delayed"] += 1
        if dm is not None:
            ln["delays"].append(dm)
        if st == "paid":
            ln["paid_count"] += 1
            ln["paid_nok"] += paid_amt
        elif st == "no_compensation":
            ln["rejected_count"] += 1

    decided = counts["paid"] + counts["no_compensation"]
    price = settings["pass_price"]
    by_month = sorted(months.values(), key=lambda x: x["month"], reverse=True)[:12]
    for m in by_month:
        m["paid_nok"] = round(m["paid_nok"], 2)
    by_week = sorted(weeks.values(), key=lambda x: x["week"], reverse=True)[:12]
    for w in by_week:
        w["paid_nok"] = round(w["paid_nok"], 2)
    by_line = []
    for ln in sorted(lines.values(), key=lambda x: (-x["total"], x["line"])):
        ds = ln.pop("delays")
        ln["avg_delay"] = round(sum(ds) / len(ds)) if ds else None
        ln["max_delay"] = max(ds) if ds else None
        ln["paid_nok"] = round(ln["paid_nok"], 2)
        by_line.append(ln)

    day_names = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
    return {
        "totals": {
            "all": len(rows),
            **counts,
            "cancelled": cancelled,
            "delayed": delayed,
            "total_paid_nok": round(total_paid, 2),
            "this_month_nok": round(this_month_nok, 2),
            "this_week_nok": round(this_week_nok, 2),
            "last_30_days_nok": round(last_30_nok, 2),
            "avg_payout_nok": round(total_paid / counts["paid"], 2) if counts["paid"] else 0.0,
            "approval_rate": round(counts["paid"] / decided * 100, 1) if decided else None,
            "avg_delay_minutes": round(sum(delay_vals) / len(delay_vals)) if delay_vals else None,
            "worst_delay": worst,
            "pass_price": price,
            "per_claim": round(price / 60, 2),
            "cap_per_30_days": round(price / 2, 2),
        },
        "by_month": by_month,
        "by_week": by_week,
        "by_line": by_line,
        "by_weekday": [{"day": day_names[i], "count": weekdays[i]} for i in range(7)],
    }


class Handler(BaseHTTPRequestHandler):
    timeout = 30

    def allow_client(self):
        if supervisor_token() and self.client_address[0] not in INGRESS_HOSTS:
            self.reply({"error": "forbidden"}, status=403)
            return False
        return True

    def reply(self, body, content_type="application/json", status=200):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if not self.allow_client():
            return
        parsed = urlsplit(self.path)
        path = parsed.path
        params = parse_qs(parsed.query)
        if path in ("/", "/index.html"):
            self.reply((STATIC_DIR / "index.html").read_bytes(), "text/html; charset=utf-8")
        elif path == "/api/claims":
            self.reply(query_claims(params))
        elif path == "/api/stats":
            self.reply(compute_stats())
        elif path == "/api/settings":
            self.reply({"settings": get_settings(), "notify_services": list_notify_services()})
        elif path == "/api/stations":
            q = params.get("q", [""])[0]
            try:
                self.reply({"stations": scan.search_stations(q)})
            except Exception as err:
                self.reply({"error": str(err)}, status=502)
        elif path == "/api/lines":
            from_nsr = params.get("from", [""])[0].strip()
            to_nsr = params.get("to", [""])[0].strip()
            try:
                self.reply({"lines": scan.find_lines(from_nsr, to_nsr)})
            except Exception as err:
                self.reply({"error": str(err)}, status=502)
        else:
            self.reply({"error": "not found"}, status=404)

    def do_POST(self):
        if not self.allow_client():
            return
        path = urlsplit(self.path).path
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return self.reply({"error": "invalid content-length"}, status=400)
        if length < 0 or length > MAX_BODY_BYTES:
            return self.reply({"error": "payload too large"}, status=413)
        try:
            payload = json.loads(self.rfile.read(length) or b"{}")
        except json.JSONDecodeError:
            return self.reply({"error": "invalid json"}, status=400)

        if path == "/api/scan":
            try:
                _, days_loaded, added = run_scan()
            except BlockingIOError as err:
                return self.reply({"error": str(err)}, status=409)
            except Exception as err:
                return self.reply({"error": str(err)}, status=502)
            return self.reply({"ok": True, "days_loaded": days_loaded, "added": added})

        if path == "/api/settings":
            try:
                validated = validate_settings(payload)
            except ValueError as err:
                return self.reply({"error": str(err)}, status=400)
            set_meta("settings", json.dumps(validated))
            return self.reply({"ok": True, "settings": validated})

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
            try:
                claim_id = int(path.rsplit("/", 1)[1])
            except ValueError:
                return self.reply({"error": "invalid id"}, status=400)
            with db_lock:
                with db:
                    db.execute(
                        "UPDATE claims SET status = ?, case_number = ?, paid_nok = ? WHERE id = ?",
                        (status, str(payload.get("case_number", "")).strip(), paid_value, claim_id),
                    )
            return self.reply({"ok": True})

        self.reply({"error": "not found"}, status=404)

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    get_settings()
    threading.Thread(target=scheduler, daemon=True).start()
    ThreadingHTTPServer(("0.0.0.0", 8099), Handler).serve_forever()
