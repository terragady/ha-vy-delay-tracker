import csv
import io
import json
import math
import os
import re
import signal
import sqlite3
import threading
import time
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import scan

DATA_DIR = Path(os.environ.get("DATA_DIR", "/data"))
STATIC_DIR = Path(__file__).parent / "static"


def load_version():
    for candidate in (Path(__file__).parent / "config.yaml", Path(__file__).resolve().parents[1] / "config.yaml"):
        if candidate.exists():
            m = re.search(r'^version:\s*["\']?([^"\'\s]+)["\']?', candidate.read_text(), re.M)
            if m:
                return m.group(1)
    return "dev"


APP_VERSION = load_version()
STATUSES = ("unclaimed", "submitted", "paid", "no_compensation", "ignored")
LOOKBACK_DAYS = 3
MAX_CATCHUP_DAYS = 14
MAX_BACKFILL_DAYS = 90
RETRY_SECONDS = 1800
MAX_BODY_BYTES = 1_048_576
INGRESS_HOSTS = {"172.30.32.2", "127.0.0.1", "::1"}
LOCAL_HOSTS = {"127.0.0.1", "::1"}
TIME_RE = re.compile(r"^([01][0-9]|2[0-3]):[0-5][0-9]$")
NOTIFY_RE = re.compile(r"^notify\.[a-z0-9_]+$")
_ingress_url = None

db = sqlite3.connect(DATA_DIR / "claims.db", check_same_thread=False)
db.row_factory = sqlite3.Row
db_lock = threading.RLock()
scan_lock = threading.Lock()
scan_state_lock = threading.Lock()
scan_state = {"running": False, "mode": "", "done": 0, "total": 0, "added": 0, "error": ""}


def migrate_v1_utc_timestamps():
    """v0.1.0-0.4.3 treated Entur v2 UTC timestamps as Oslo local time.
    Recover the raw UTC instant from dep_utc and recompute dep_local, dep_utc, arr_local, and note."""
    rows = db.execute("SELECT id, operating_date, dep_local, dep_utc, arr_local, note FROM claims").fetchall()
    repl_re = re.compile(r"^(Replacement \S+ )(\d{2}:\d{2})( from .*)$")
    updates = []
    for r in rows:
        if not r["dep_utc"]:
            continue
        try:
            old_utc = datetime.strptime(r["dep_utc"], "%Y-%m-%dT%H:%MZ").replace(tzinfo=timezone.utc)
        except ValueError:
            continue
        # Old code did: raw.replace(tzinfo=scan.OSLO).astimezone(UTC) == old_utc
        raw_wall = old_utc.astimezone(scan.OSLO)
        true_dep_utc = raw_wall.replace(tzinfo=timezone.utc)
        true_dep_local = true_dep_utc.astimezone(scan.OSLO)

        new_arr_local = r["arr_local"]
        if r["arr_local"] and len(r["arr_local"]) == 5 and r["dep_local"] and len(r["dep_local"]) == 5:
            try:
                ah, am = map(int, r["arr_local"].split(":"))
                arr_utc = true_dep_utc.replace(hour=ah, minute=am)
                if r["arr_local"] < r["dep_local"]:
                    arr_utc += timedelta(days=1)
                new_arr_local = arr_utc.astimezone(scan.OSLO).strftime("%H:%M")
            except ValueError:
                pass

        new_note = r["note"]
        if new_note:
            m = repl_re.match(new_note)
            if m:
                try:
                    rh, rm = map(int, m.group(2).split(":"))
                    repl_utc = true_dep_utc.replace(hour=rh, minute=rm)
                    if m.group(2) < (r["dep_local"] or ""):
                        repl_utc += timedelta(days=1)
                    new_note = f"{m.group(1)}{repl_utc.astimezone(scan.OSLO).strftime('%H:%M')}{m.group(3)}"
                except ValueError:
                    pass

        updates.append((
            true_dep_local.strftime("%H:%M"),
            true_dep_utc.strftime("%Y-%m-%dT%H:%MZ"),
            new_arr_local,
            new_note,
            r["id"],
        ))

    if updates:
        db.executemany(
            "UPDATE claims SET dep_local = ?, dep_utc = ?, arr_local = ?, note = ? WHERE id = ?",
            updates,
        )


LEG_FIELDS = (
    "trip", "from_name", "from_nsr", "to_name", "to_nsr",
    "dep_local", "dep_utc", "arr_local", "kind", "delay_minutes", "note",
)


def extract_leg(row):
    return {k: row[k] for k in LEG_FIELDS}


def parse_legs(row):
    raw = row["legs_json"] if "legs_json" in row.keys() else "[]"
    try:
        parsed = json.loads(raw or "[]")
    except (TypeError, ValueError):
        parsed = []
    if not isinstance(parsed, list) or not parsed:
        return [extract_leg(row)]
    return [extract_leg(leg) for leg in parsed if isinstance(leg, dict) and leg.get("from_nsr") and leg.get("to_nsr")]


def merge_legs(existing, incoming):
    merged = []
    seen = set()
    for leg in [*existing, *incoming]:
        sig = (leg["from_nsr"], leg["to_nsr"])
        if sig in seen:
            continue
        seen.add(sig)
        merged.append(extract_leg(leg))
    return merged


def migrate_v2_group_by_train():
    """Groups legacy per-route rows (key = trainId|from|to) into one row per train with legs_json."""
    rows = db.execute("SELECT * FROM claims ORDER BY id ASC").fetchall()
    groups = {}
    for r in rows:
        train_id = r["key"].split("|", 1)[0]
        groups.setdefault(train_id, []).append(r)

    rank = {"paid": 0, "submitted": 1, "no_compensation": 2, "ignored": 3, "unclaimed": 4}
    for train_id, group in groups.items():
        primary = min(group, key=lambda r: (rank.get(r["status"], 5), r["id"]))
        ordered = [primary, *(r for r in group if r["id"] != primary["id"])]
        legs = merge_legs([], [extract_leg(r) for r in ordered])
        for dup in group:
            if dup["id"] != primary["id"]:
                db.execute("DELETE FROM claims WHERE id = ?", (dup["id"],))
        db.execute(
            "UPDATE claims SET key = ?, legs_json = ? WHERE id = ?",
            (train_id, json.dumps(legs), primary["id"]),
        )


def init_db():
    with db_lock:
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
                notified INTEGER NOT NULL DEFAULT 0,
                submitted_at TEXT,
                legs_json TEXT NOT NULL DEFAULT '[]'
            );
            CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
            """
        )
        ver = db.execute("PRAGMA user_version").fetchone()[0]
        if ver < 1:
            cols = {r["name"] for r in db.execute("PRAGMA table_info(claims)").fetchall()}
            with db:
                if "submitted_at" not in cols:
                    db.execute("ALTER TABLE claims ADD COLUMN submitted_at TEXT")
                db.execute("PRAGMA user_version = 1")
            ver = 1
        if ver < 2:
            with db:
                migrate_v1_utc_timestamps()
                db.execute("PRAGMA user_version = 2")
            ver = 2
        if ver < 3:
            cols = {r["name"] for r in db.execute("PRAGMA table_info(claims)").fetchall()}
            with db:
                if "legs_json" not in cols:
                    db.execute("ALTER TABLE claims ADD COLUMN legs_json TEXT NOT NULL DEFAULT '[]'")
                migrate_v2_group_by_train()
                db.execute("PRAGMA user_version = 3")


init_db()


def get_meta(key):
    with db_lock:
        row = db.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else None


def set_meta(key, value):
    with db_lock:
        with db:
            db.execute("INSERT OR REPLACE INTO meta VALUES (?, ?)", (key, value))


def get_scan_state():
    with scan_state_lock:
        return dict(scan_state)


def set_scan_state(**updates):
    with scan_state_lock:
        scan_state.update(updates)


def scan_health():
    return {
        "last_scan": get_meta("last_scan"),
        "last_archive_date": get_meta("last_archive_date"),
        "last_scan_error": get_meta("last_scan_error") or "",
    }


def normalize_trip(trip):
    if not isinstance(trip, dict):
        raise ValueError("Each route must be an object")
    raw_lines = trip.get("lines", [])
    if not isinstance(raw_lines, list):
        raise ValueError("Route lines must be a list")
    lines = [str(x).strip()[:20] for x in raw_lines if str(x).strip()]
    from_name = str(trip.get("from_name", "")).strip()[:80]
    to_name = str(trip.get("to_name", "")).strip()[:80]
    name = str(trip.get("name", "")).strip()[:120] or f"{from_name} to {to_name}"
    return {
        "name": name,
        "from_name": from_name,
        "from_nsr": str(trip.get("from_nsr", "")).strip()[:40],
        "to_name": to_name,
        "to_nsr": str(trip.get("to_nsr", "")).strip()[:40],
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
        "trips": [normalize_trip(t) for t in raw.get("trips", []) if isinstance(t, dict)],
    }


def get_settings():
    saved = get_meta("settings")
    if saved:
        data = json.loads(saved)
        data.setdefault("bank_account", "")
        data["trips"] = [normalize_trip(t) for t in data.get("trips", []) if isinstance(t, dict)]
        return data
    seeded = load_options_file()
    set_meta("settings", json.dumps(seeded))
    return seeded


def validate_notify_service(value):
    service = str(value or "").strip()
    if service and not NOTIFY_RE.match(service):
        raise ValueError("notify_service must look like notify.mobile_app_...")
    return service


def validate_settings(payload):
    if not isinstance(payload, dict):
        raise ValueError("Settings payload must be a JSON object")
    scan_time = str(payload.get("scan_time") or "08:00").strip()
    if not TIME_RE.match(scan_time):
        raise ValueError("scan_time must be HH:MM")
    raw_price = payload.get("pass_price", 0)
    if isinstance(raw_price, bool):
        raise ValueError("pass_price must be an integer")
    try:
        pass_price = int(raw_price or 0)
    except (TypeError, ValueError):
        raise ValueError("pass_price must be an integer")
    if pass_price < 0 or pass_price > 100_000:
        raise ValueError("pass_price must be between 0 and 100000")

    notify_service = validate_notify_service(payload.get("notify_service"))
    contact_name = str(payload.get("contact_name") or "").strip()
    contact_email = str(payload.get("contact_email") or "").strip()
    if len(contact_name) > 120 or len(contact_email) > 160:
        raise ValueError("Contact name or email is too long")

    bank_account = re.sub(r"[\s.]", "", str(payload.get("bank_account") or ""))
    if bank_account and not re.fullmatch(r"\d{11}", bank_account):
        raise ValueError("Norwegian bank account must be 11 digits")

    raw_trips = payload.get("trips", [])
    if not isinstance(raw_trips, list):
        raise ValueError("trips must be a list")
    if len(raw_trips) > 50:
        raise ValueError("At most 50 routes are supported")

    trips, seen = [], set()
    for raw in raw_trips:
        trip = normalize_trip(raw)
        if not (trip["from_name"] and trip["from_nsr"] and trip["to_name"] and trip["to_nsr"]):
            raise ValueError(f"Incomplete route: {trip['name'] or 'unnamed'}")
        if not (trip["from_nsr"].startswith("NSR:StopPlace:") and trip["to_nsr"].startswith("NSR:StopPlace:")):
            raise ValueError(f"Invalid NSR code on route: {trip['name']}")
        if trip["from_nsr"] == trip["to_nsr"]:
            raise ValueError(f"From and To stations must differ: {trip['name']}")
        sig = (trip["from_nsr"], trip["to_nsr"], tuple(sorted(l.casefold() for l in trip["lines"])))
        if sig in seen:
            continue
        seen.add(sig)
        trips.append(trip)

    return {
        "notify_service": notify_service,
        "scan_time": scan_time,
        "pass_price": pass_price,
        "contact_name": contact_name,
        "contact_email": contact_email,
        "bank_account": bank_account,
        "trips": trips,
    }


def add_months(day, months):
    month_index = day.month - 1 + months
    year, month = day.year + month_index // 12, month_index % 12 + 1
    last_day = (date(year + (month == 12), month % 12 + 1, 1) - timedelta(days=1)).day
    return date(year, month, min(day.day, last_day))


def supervisor_token():
    return os.environ.get("SUPERVISOR_TOKEN") or os.environ.get("HASSIO_TOKEN") or ""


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
    except Exception as err:
        print(f"Could not list notify services: {err}", flush=True)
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
        except Exception as err:
            print(f"Could not resolve ingress slug: {err}", flush=True)
    return "/hassio/ingress/local_vy_delay_tracker"


def notify(title, message, service_override=None):
    raw_service = service_override if service_override is not None else get_settings().get("notify_service", "")
    full_service = validate_notify_service(raw_service)
    if not full_service:
        return False
    service = urllib.parse.quote(full_service.removeprefix("notify."), safe="")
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
    return True


def describe(claim):
    if claim["kind"] == "cancelled":
        suffix = "cancelled" + (f", next train {claim['delay_minutes']} min late" if claim["delay_minutes"] else "")
    else:
        suffix = f"{claim['delay_minutes']} min late"
    return f"{claim['trip']} {claim['operating_date']} {claim['dep_local']}: {suffix}"


def notify_new_claims():
    if not get_settings().get("notify_service", "").strip():
        return
    with db_lock:
        rows = db.execute("SELECT * FROM claims WHERE notified = 0 AND status = 'unclaimed'").fetchall()
    if not rows:
        return
    lines = [describe(r) for r in rows[:5]]
    if len(rows) > 5:
        lines.append(f"+ {len(rows) - 5} more in Vy Delays")
    message = "\n".join(lines)
    title = "Vy delay to claim" if len(rows) == 1 else f"{len(rows)} Vy delays to claim"
    if notify(title, message):
        with db_lock:
            with db:
                db.executemany("UPDATE claims SET notified = 1 WHERE id = ?", [(r["id"],) for r in rows])


def catchup_days(yesterday):
    days = [yesterday - timedelta(days=i) for i in range(LOOKBACK_DAYS)]
    last_day = get_meta("last_scanned_day")
    if last_day:
        try:
            start = max(date.fromisoformat(last_day) + timedelta(days=1), yesterday - timedelta(days=MAX_CATCHUP_DAYS - 1))
            extra = []
            cur = yesterday
            while cur >= start:
                if cur not in days:
                    extra.append(cur)
                cur -= timedelta(days=1)
            days.extend(extra)
        except ValueError:
            pass
    return sorted(set(days), reverse=True)


def scan_days(days, notify_after=True, mode="scan", update_cursor=True):
    """Scans the given operating dates for enabled routes.
    Returns (latest_available, days_loaded, added_count)."""
    if not scan_lock.acquire(blocking=False):
        raise BlockingIOError("Scan already in progress")
    set_scan_state(running=True, mode=mode, done=0, total=len(days), added=0, error="")
    try:
        trips = [t for t in get_settings()["trips"] if t.get("enabled", True)]
        latest_available = False
        days_loaded = 0
        added = 0
        newest_loaded = None
        errors = []

        if trips:
            for idx, day in enumerate(days):
                try:
                    text = scan.fetch_day(day)
                    if text is not None:
                        days_loaded += 1
                        if idx == 0:
                            latest_available = True
                        if newest_loaded is None or day > newest_loaded:
                            newest_loaded = day
                        journeys = scan.group_journeys(text)
                        batch = []
                        for trip in trips:
                            batch.extend(scan.find_qualifying(journeys, trip))
                        if batch:
                            notified_val = 0 if notify_after else 1
                            by_train = {}
                            for claim in batch:
                                by_train.setdefault(claim["key"], []).append(claim)
                            with db_lock:
                                with db:
                                    for train_id, train_claims in by_train.items():
                                        new_legs = merge_legs([], [extract_leg(c) for c in train_claims])
                                        existing = db.execute("SELECT * FROM claims WHERE key = ?", (train_id,)).fetchone()
                                        if existing is None:
                                            row = {**train_claims[0], "notified": notified_val, "legs_json": json.dumps(new_legs)}
                                            columns = ", ".join(row)
                                            marks = ", ".join(f":{k}" for k in row)
                                            db.execute(f"INSERT INTO claims ({columns}) VALUES ({marks})", row)
                                            added += 1
                                        else:
                                            cur_legs = parse_legs(existing)
                                            merged = merge_legs(cur_legs, new_legs)
                                            if merged != cur_legs:
                                                db.execute(
                                                    "UPDATE claims SET legs_json = ? WHERE id = ?",
                                                    (json.dumps(merged), existing["id"]),
                                                )
                except Exception as err:
                    msg = f"{day.isoformat()}: {err}"
                    print(f"Scan day failed ({msg})", flush=True)
                    errors.append(msg)
                set_scan_state(done=idx + 1, added=added)

        now_iso = datetime.now(scan.OSLO).isoformat(timespec="minutes")
        set_meta("last_scan", now_iso)
        if newest_loaded is not None:
            prev_archive = get_meta("last_archive_date") or ""
            if newest_loaded.isoformat() > prev_archive:
                set_meta("last_archive_date", newest_loaded.isoformat())
            if update_cursor:
                prev_cursor = get_meta("last_scanned_day") or ""
                if newest_loaded.isoformat() > prev_cursor:
                    set_meta("last_scanned_day", newest_loaded.isoformat())

        if notify_after:
            try:
                notify_new_claims()
            except Exception as err:
                errors.append(f"notify: {err}")

        if errors:
            summary_err = "; ".join(errors[:2]) + (f" (+{len(errors) - 2} more)" if len(errors) > 2 else "")
            set_meta("last_scan_error", summary_err)
            set_scan_state(error=summary_err)
            if days_loaded == 0 and trips:
                raise RuntimeError(summary_err)
        else:
            set_meta("last_scan_error", "")

        return latest_available, days_loaded, added
    finally:
        set_scan_state(running=False)
        scan_lock.release()


def run_scan():
    yesterday = datetime.now(scan.OSLO).date() - timedelta(days=1)
    return scan_days(catchup_days(yesterday), notify_after=True, mode="scan", update_cursor=True)


def start_backfill(num_days):
    if num_days < 1 or num_days > MAX_BACKFILL_DAYS:
        raise ValueError(f"days must be between 1 and {MAX_BACKFILL_DAYS}")
    if not any(t.get("enabled", True) for t in get_settings()["trips"]):
        raise ValueError("Enable at least one route before running backfill")
    if scan_lock.locked():
        raise BlockingIOError("Scan already in progress")
    yesterday = datetime.now(scan.OSLO).date() - timedelta(days=1)
    days = [yesterday - timedelta(days=i) for i in range(num_days)]

    def worker():
        try:
            scan_days(days, notify_after=False, mode=f"backfill ({num_days}d)", update_cursor=False)
        except Exception as err:
            print(f"Backfill failed: {err}", flush=True)

    threading.Thread(target=worker, daemon=True).start()


def scheduler():
    last_attempt = 0.0
    while True:
        try:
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
        except Exception as err:
            print(f"Scheduler error: {err}", flush=True)
        time.sleep(60)


def serialize(row, settings):
    claim = dict(row)
    legs = parse_legs(row)
    contact_name = settings.get("contact_name", "")
    contact_email = settings.get("contact_email", "")
    bank_account = settings.get("bank_account", "")
    claim["claim_url"] = scan.claim_url(claim, contact_name, contact_email, bank_account)
    claim["legs"] = [
        {
            **leg,
            "claim_url": scan.claim_url(
                {**claim, **leg},
                contact_name,
                contact_email,
                bank_account,
            ),
        }
        for leg in legs
    ]
    claim.pop("legs_json", None)
    claim["deadline"] = add_months(date.fromisoformat(claim["operating_date"]), 3).isoformat()
    return claim


def build_claim_filters(params):
    status = params.get("status", ["all"])[0]
    line = params.get("line", [""])[0].strip()
    station = params.get("station", [""])[0].strip()
    q = params.get("q", [""])[0].strip()

    base_where, base_args = [], []
    if line:
        base_where.append("line = ?")
        base_args.append(line)
    if station:
        base_where.append(
            "(from_name = ? OR to_name = ? OR EXISTS ("
            "SELECT 1 FROM json_each(legs_json) "
            "WHERE json_extract(value, '$.from_name') = ? OR json_extract(value, '$.to_name') = ?))"
        )
        base_args.extend([station, station, station, station])
    if q:
        esc = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        pat = f"%{esc}%"
        base_where.append(
            "(case_number LIKE ? ESCAPE '\\' OR trip LIKE ? ESCAPE '\\' OR operating_date LIKE ? ESCAPE '\\' OR line LIKE ? ESCAPE '\\')"
        )
        base_args.extend([pat, pat, pat, pat])
    return status, base_where, base_args


def query_claims(params):
    settings = get_settings()
    status, base_where, base_args = build_claim_filters(params)
    try:
        page = max(1, int(params.get("page", ["1"])[0]))
        page_size = min(100, max(1, int(params.get("page_size", ["20"])[0])))
    except ValueError:
        page, page_size = 1, 20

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
                "SELECT DISTINCT from_name AS s FROM claims "
                "UNION SELECT DISTINCT to_name AS s FROM claims "
                "UNION SELECT DISTINCT json_extract(j.value, '$.from_name') AS s FROM claims, json_each(claims.legs_json) AS j "
                "UNION SELECT DISTINCT json_extract(j.value, '$.to_name') AS s FROM claims, json_each(claims.legs_json) AS j "
                "ORDER BY s"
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
        "has_routes": bool(settings["trips"]),
        "pass_price": price,
        "per_claim": round(price / 60, 2),
        "cap_per_30_days": round(price / 2, 2),
        "total_paid": round(total_paid, 2),
        **scan_health(),
    }


def export_claims_csv(params):
    status, base_where, base_args = build_claim_filters(params)
    item_where = list(base_where)
    item_args = list(base_args)
    if status in STATUSES:
        item_where.append("status = ?")
        item_args.append(status)
    item_sql = (" WHERE " + " AND ".join(item_where)) if item_where else ""

    with db_lock:
        rows = db.execute(
            f"SELECT * FROM claims{item_sql} ORDER BY operating_date DESC, dep_local DESC",
            item_args,
        ).fetchall()

    buf = io.StringIO()
    cols = [
        "operating_date", "dep_local", "arr_local", "line", "from_name", "to_name",
        "kind", "delay_minutes", "note", "status", "case_number", "submitted_at", "paid_nok", "deadline",
    ]
    writer = csv.writer(buf)
    writer.writerow(cols)
    for r in rows:
        deadline = add_months(date.fromisoformat(r["operating_date"]), 3).isoformat()
        writer.writerow([
            r["operating_date"], r["dep_local"], r["arr_local"], r["line"], r["from_name"], r["to_name"],
            r["kind"], "" if r["delay_minutes"] is None else r["delay_minutes"], r["note"],
            r["status"], r["case_number"], r["submitted_at"] or "",
            "" if r["paid_nok"] is None else r["paid_nok"], deadline,
        ])
    return buf.getvalue().encode("utf-8")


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
    months, weeks, lines, hours = {}, {}, {}, {}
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

        dep_hour = (r["dep_local"] or "")[:2]
        if dep_hour.isdigit():
            hr = hours.setdefault(dep_hour, {"hour": f"{dep_hour}:00", "count": 0, "cancelled": 0, "delayed": 0})
            hr["count"] += 1
            hr["cancelled" if r["kind"] == "cancelled" else "delayed"] += 1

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
    by_hour = [hours[k] for k in sorted(hours)]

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
        "by_hour": by_hour,
    }


class Handler(BaseHTTPRequestHandler):
    timeout = 30

    def allow_client(self):
        allowed = INGRESS_HOSTS if supervisor_token() else LOCAL_HOSTS
        if self.client_address[0] not in allowed:
            self.reply({"error": "forbidden"}, status=403)
            return False
        return True

    def reply(self, body, content_type="application/json", status=200, extra_headers=None):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        for k, v in (extra_headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if not self.allow_client():
            return
        parsed = urlsplit(self.path)
        path = parsed.path
        params = parse_qs(parsed.query)
        if path in ("/", "/index.html"):
            self.reply(
                (STATIC_DIR / "index.html").read_bytes(),
                "text/html; charset=utf-8",
                extra_headers={"Cache-Control": "no-cache"},
            )
        elif path == "/styles.css":
            self.reply(
                (STATIC_DIR / "styles.css").read_bytes(),
                "text/css; charset=utf-8",
                extra_headers={"Cache-Control": "no-cache"},
            )
        elif path == "/app.js":
            self.reply(
                (STATIC_DIR / "app.js").read_bytes(),
                "application/javascript; charset=utf-8",
                extra_headers={"Cache-Control": "no-cache"},
            )
        elif path == "/api/claims":
            self.reply(query_claims(params))
        elif path == "/api/claims.csv":
            self.reply(
                export_claims_csv(params),
                "text/csv; charset=utf-8",
                extra_headers={"Content-Disposition": 'attachment; filename="vy-claims.csv"'},
            )
        elif path == "/api/stats":
            self.reply(compute_stats())
        elif path == "/api/scan-status":
            self.reply({**get_scan_state(), **scan_health()})
        elif path == "/api/settings":
            self.reply({"settings": get_settings(), "notify_services": list_notify_services(), "version": APP_VERSION})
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
        if not isinstance(payload, dict):
            return self.reply({"error": "payload must be a JSON object"}, status=400)

        if path == "/api/scan":
            try:
                _, days_loaded, added = run_scan()
            except BlockingIOError as err:
                return self.reply({"error": str(err)}, status=409)
            except Exception as err:
                return self.reply({"error": str(err)}, status=502)
            return self.reply({"ok": True, "days_loaded": days_loaded, "added": added})

        if path == "/api/backfill":
            raw_days = payload.get("days", 30)
            if isinstance(raw_days, bool):
                return self.reply({"error": "days must be an integer"}, status=400)
            try:
                num_days = int(raw_days)
                start_backfill(num_days)
            except ValueError as err:
                return self.reply({"error": str(err)}, status=400)
            except BlockingIOError as err:
                return self.reply({"error": str(err)}, status=409)
            return self.reply({"ok": True, "total": num_days}, status=202)

        if path == "/api/test-notify":
            try:
                service = payload.get("notify_service")
                sent = notify(
                    "Vy Delay Tracker",
                    "Test notification from Home Assistant.",
                    service_override=service if service is not None else None,
                )
            except ValueError as err:
                return self.reply({"error": str(err)}, status=400)
            except Exception as err:
                return self.reply({"error": str(err)}, status=502)
            if not sent:
                return self.reply({"error": "Pick a notify service first"}, status=400)
            return self.reply({"ok": True})

        if path == "/api/settings":
            try:
                validated = validate_settings(payload)
            except ValueError as err:
                return self.reply({"error": str(err)}, status=400)
            set_meta("settings", json.dumps(validated))
            return self.reply({"ok": True, "settings": validated})

        if path == "/api/claims/reset":
            if not scan_lock.acquire(blocking=False):
                return self.reply({"error": "Cannot reset while a scan is running"}, status=409)
            try:
                today_iso = datetime.now(scan.OSLO).date().isoformat()
                with db_lock:
                    with db:
                        cur = db.execute("DELETE FROM claims")
                        db.execute(
                            "DELETE FROM meta WHERE key IN ('last_scan', 'last_archive_date', 'last_scan_error', 'last_scanned_day')"
                        )
                        # Keep today marked scanned so the scheduler does not re-import old days right away.
                        db.execute("INSERT OR REPLACE INTO meta VALUES ('last_scan_date', ?)", (today_iso,))
                return self.reply({"ok": True, "deleted": cur.rowcount})
            finally:
                scan_lock.release()

        if path == "/api/claims/bulk-ignore":
            raw_ids = payload.get("ids")
            if not isinstance(raw_ids, list) or not raw_ids or len(raw_ids) > 200:
                return self.reply({"error": "ids must be a non-empty list (max 200)"}, status=400)
            try:
                ids = [int(x) for x in raw_ids if not isinstance(x, bool)]
            except (TypeError, ValueError):
                return self.reply({"error": "ids must be integers"}, status=400)
            if len(ids) != len(raw_ids):
                return self.reply({"error": "ids must be integers"}, status=400)
            marks = ", ".join("?" for _ in ids)
            with db_lock:
                with db:
                    cur = db.execute(f"UPDATE claims SET status = 'ignored' WHERE id IN ({marks})", ids)
            return self.reply({"ok": True, "updated": cur.rowcount})

        if path.startswith("/api/claims/"):
            status = payload.get("status")
            if status not in STATUSES:
                return self.reply({"error": "invalid status"}, status=400)
            paid = payload.get("paid_nok")
            if status == "no_compensation" or paid in (None, ""):
                paid_value = None
            elif isinstance(paid, bool):
                return self.reply({"error": "invalid paid_nok"}, status=400)
            else:
                try:
                    paid_value = float(paid)
                except (TypeError, ValueError):
                    return self.reply({"error": "invalid paid_nok"}, status=400)
                if not math.isfinite(paid_value) or paid_value < 0:
                    return self.reply({"error": "paid_nok must be 0 or greater"}, status=400)
            try:
                claim_id = int(path.rsplit("/", 1)[1])
            except ValueError:
                return self.reply({"error": "invalid id"}, status=400)
            case_number = str(payload.get("case_number", "")).strip()[:80]
            raw_leg_index = payload.get("leg_index")
            leg_index = None
            if raw_leg_index is not None:
                if isinstance(raw_leg_index, bool):
                    return self.reply({"error": "invalid leg_index"}, status=400)
                try:
                    leg_index = int(raw_leg_index)
                except (TypeError, ValueError):
                    return self.reply({"error": "invalid leg_index"}, status=400)

            today_iso = datetime.now(scan.OSLO).date().isoformat()
            with db_lock:
                existing = db.execute("SELECT * FROM claims WHERE id = ?", (claim_id,)).fetchone()
                if existing is None:
                    return self.reply({"error": "claim not found"}, status=404)

                leg_updates = {}
                if leg_index is not None:
                    legs = parse_legs(existing)
                    if leg_index < 0 or leg_index >= len(legs):
                        return self.reply({"error": "leg_index out of range"}, status=400)
                    leg_updates = legs[leg_index]

                with db:
                    set_clauses = ["status = ?", "case_number = ?", "paid_nok = ?"]
                    args = [status, case_number, paid_value]
                    if status == "submitted":
                        set_clauses.append("submitted_at = COALESCE(submitted_at, ?)")
                        args.append(today_iso)
                    for col, val in leg_updates.items():
                        set_clauses.append(f"{col} = ?")
                        args.append(val)
                    args.append(claim_id)
                    db.execute(f"UPDATE claims SET {', '.join(set_clauses)} WHERE id = ?", args)
            return self.reply({"ok": True})

        self.reply({"error": "not found"}, status=404)

    def log_message(self, *args):
        pass


def main():
    get_settings()
    server = ThreadingHTTPServer(("0.0.0.0", 8099), Handler)

    def handle_stop(signum, frame):
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, handle_stop)
    signal.signal(signal.SIGINT, handle_stop)
    threading.Thread(target=scheduler, daemon=True).start()
    try:
        server.serve_forever()
    finally:
        server.server_close()
        with db_lock:
            db.close()


if __name__ == "__main__":
    main()
