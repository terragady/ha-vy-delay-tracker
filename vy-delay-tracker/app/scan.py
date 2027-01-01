import csv
import gzip
import io
import json
import urllib.error
import urllib.request
from datetime import datetime, timezone
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

OSLO = ZoneInfo("Europe/Oslo")
FILE_URL = "https://storage.googleapis.com/siri_et_files_data-entur-no/siri-et/daily/{date}/VYG/000000000000.csv.gz"
GEOCODER_URL = "https://api.entur.io/geocoder/v1/autocomplete"
JOURNEY_PLANNER_URL = "https://api.entur.io/journey-planner/v3/graphql"
CLAIM_FORM = "https://www.vy.no/kundeservice/skjema/prisavslag-og-erstatning"
MIN_DELAY_MINUTES = 30
LINES_QUERY = """
query($from: String!, $to: String!) {
  a: stopPlace(id: $from) { quays { lines { id publicCode transportMode } } }
  b: stopPlace(id: $to) { quays { lines { id publicCode transportMode } } }
}
"""


def search_stations(query):
    query = query.strip()
    if len(query) < 2:
        return []
    url = f"{GEOCODER_URL}?{urlencode({'text': query, 'layers': 'venue', 'categories': 'railStation', 'size': 8})}"
    req = urllib.request.Request(url, headers={"ET-Client-Name": "ha-vy-delay-tracker"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        data = json.loads(resp.read())
    results = []
    for feat in data.get("features", []):
        props = feat.get("properties", {})
        nsr = props.get("id", "")
        label = props.get("name", "")
        if nsr.startswith("NSR:StopPlace:") and label:
            results.append({"name": label.removesuffix(" stasjon"), "label": label, "nsr": nsr})
    return results


def find_lines(from_nsr, to_nsr):
    """Returns sorted Vy rail line publicCodes serving both StopPlaces."""
    if not (from_nsr.startswith("NSR:StopPlace:") and to_nsr.startswith("NSR:StopPlace:")):
        return []
    body = json.dumps({"query": LINES_QUERY, "variables": {"from": from_nsr, "to": to_nsr}}).encode()
    req = urllib.request.Request(
        JOURNEY_PLANNER_URL,
        body,
        {"Content-Type": "application/json", "ET-Client-Name": "ha-vy-delay-tracker"},
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        data = json.loads(resp.read()).get("data") or {}

    def vy_lines(stop_place):
        found = {}
        for quay in (stop_place or {}).get("quays") or []:
            for line in quay.get("lines") or []:
                line_id = line.get("id") or ""
                code = (line.get("publicCode") or "").strip()
                if line.get("transportMode") == "rail" and line_id.startswith("VYG:") and code:
                    found[line_id] = code
        return found

    lines_a = vy_lines(data.get("a"))
    lines_b = vy_lines(data.get("b"))
    return sorted({lines_a[k] for k in lines_a.keys() & lines_b.keys()})


def fetch_day(day):
    """Returns the CSV text for an operating date, or None if Entur has not published it."""
    try:
        with urllib.request.urlopen(FILE_URL.format(date=day.isoformat()), timeout=60) as resp:
            return gzip.decompress(resp.read()).decode("utf-8")
    except urllib.error.HTTPError as err:
        if err.code in (403, 404):
            return None
        raise


def local_time(value):
    # Entur's v2 SIRI-ET daily archive stores real UTC timestamps; convert to Oslo local time.
    if not value or len(value) < 19:
        return None
    try:
        return datetime.strptime(value[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc).astimezone(OSLO)
    except ValueError:
        return None


def whole_minutes(moment):
    return moment.replace(second=0, microsecond=0)


def norm(name):
    return (name or "").casefold().strip().removesuffix(" stasjon")


def is_true(value):
    return (value or "").strip().lower() == "true"


def group_journeys(text):
    journeys = {}
    for row in csv.DictReader(io.StringIO(text)):
        jid = (row.get("datedServiceJourneyId") or "").strip()
        try:
            seq = int(row.get("sequenceNr") or "")
        except ValueError:
            continue
        if not jid:
            continue
        row["_seq"] = seq
        journeys.setdefault(jid, []).append(row)
    for calls in journeys.values():
        calls.sort(key=lambda c: c["_seq"])
    return journeys


def is_cancelled(calls, call_a, call_b):
    return (
        is_true(calls[0].get("journeyCancellation"))
        or is_true(call_a.get("stopCancellation"))
        or is_true(call_b.get("stopCancellation"))
    )


def partial_cancellation_note(calls):
    """Returns a short note when only part of the train's stops were cancelled, or '' if whole train."""
    if is_true(calls[0].get("journeyCancellation")):
        return ""
    flags = [is_true(c.get("stopCancellation")) for c in calls]
    if all(flags) or not any(flags):
        return ""
    names = [(c.get("stopPointName") or "").removesuffix(" stasjon") for c in calls]
    cancelled_idx = [i for i, f in enumerate(flags) if f and names[i]]
    if not cancelled_idx:
        return ""
    if len(cancelled_idx) == 1:
        return f"Cancelled at {names[cancelled_idx[0]]}"
    if flags[-1] and not flags[0]:
        start = len(flags) - 1
        while start > 0 and flags[start - 1]:
            start -= 1
        if names[start]:
            return f"Cancelled from {names[start]}"
    if flags[0] and not flags[-1]:
        end = 0
        while end + 1 < len(flags) and flags[end + 1]:
            end += 1
        if names[end]:
            return f"Cancelled to {names[end]}"
    return f"Cancelled {names[cancelled_idx[0]]} to {names[cancelled_idx[-1]]}"


def served_journeys(journeys, name_a, name_b):
    served = []
    for calls in journeys.values():
        call_a = next((c for c in calls if norm(c.get("stopPointName")) == name_a), None)
        call_b = next((c for c in calls if norm(c.get("stopPointName")) == name_b), None)
        if call_a and call_b and call_a["_seq"] < call_b["_seq"]:
            if local_time(call_a.get("aimedDepartureTime")) and local_time(call_b.get("aimedArrivalTime")):
                served.append((calls, call_a, call_b))
    return served


def minutes_between(later, earlier):
    # Convert to UTC before subtracting so DST transitions measure elapsed time, not wall time.
    later_utc = whole_minutes(later).astimezone(timezone.utc)
    earlier_utc = whole_minutes(earlier).astimezone(timezone.utc)
    return int((later_utc - earlier_utc).total_seconds() // 60)


def find_qualifying(journeys, trip):
    """Journeys on the trip that arrived more than 30 minutes late, or were cancelled and
    whose replacement (next running train from A to B) arrived more than 30 minutes late."""
    name_a, name_b = norm(trip["from_name"]), norm(trip["to_name"])
    lines = {line.casefold() for line in trip.get("lines", []) if line}
    served = served_journeys(journeys, name_a, name_b)
    replacements = sorted(
        (s for s in served if not is_cancelled(*s)),
        key=lambda s: local_time(s[1]["aimedDepartureTime"]),
    )

    found = []
    for calls, call_a, call_b in served:
        line = (calls[0].get("lineRef") or "").split(":")[-1]
        if not line or (lines and line.casefold() not in lines):
            continue
        aimed_dep = local_time(call_a["aimedDepartureTime"])
        aimed_arr = local_time(call_b["aimedArrivalTime"])
        if not aimed_dep or not aimed_arr:
            continue

        if is_cancelled(calls, call_a, call_b):
            kind = "cancelled"
            replacement = next(
                (r for r in replacements if local_time(r[1]["aimedDepartureTime"]) > aimed_dep), None
            )
            if replacement:
                actual_arr = local_time(replacement[2].get("arrivalTime"))
                repl_arr = actual_arr or local_time(replacement[2].get("aimedArrivalTime"))
                if not repl_arr:
                    delay, note = None, "Replacement arrival time unavailable"
                else:
                    delay = minutes_between(repl_arr, aimed_arr)
                    note = "Replacement {} {} from {}{}".format(
                        (replacement[0][0].get("lineRef") or "").split(":")[-1],
                        local_time(replacement[1]["aimedDepartureTime"]).strftime("%H:%M"),
                        trip["from_name"],
                        "" if actual_arr else " (scheduled)",
                    )
            else:
                delay, note = None, "No later train that day"
            if delay is not None and delay <= MIN_DELAY_MINUTES:
                continue
            partial = partial_cancellation_note(calls)
            if partial:
                note = f"{partial} · {note}" if note else partial
        else:
            kind, note = "delay", ""
            actual_arr = local_time(call_b.get("arrivalTime"))
            if not actual_arr:
                continue
            delay = minutes_between(actual_arr, aimed_arr)
            if delay <= MIN_DELAY_MINUTES:
                continue

        found.append(
            {
                "key": calls[0]["datedServiceJourneyId"],
                "trip": trip["name"],
                "from_name": trip["from_name"],
                "from_nsr": trip["from_nsr"],
                "to_name": trip["to_name"],
                "to_nsr": trip["to_nsr"],
                "line": line,
                "operating_date": calls[0]["operatingDate"],
                "dep_local": aimed_dep.strftime("%H:%M"),
                "dep_utc": aimed_dep.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%MZ"),
                "arr_local": aimed_arr.strftime("%H:%M"),
                "final_stop": next(
                    (c.get("stopPointName", "") for c in reversed(calls) if c.get("stopPointName")), ""
                ).removesuffix(" stasjon"),
                "kind": kind,
                "delay_minutes": delay,
                "note": note,
            }
        )
    return found


def claim_url(claim, contact_name="", contact_email="", bank_account=""):
    dep_date = claim["operating_date"]
    if claim.get("dep_utc"):
        try:
            dep_date = (
                datetime.strptime(claim["dep_utc"], "%Y-%m-%dT%H:%MZ")
                .replace(tzinfo=timezone.utc)
                .astimezone(OSLO)
                .date()
                .isoformat()
            )
        except ValueError:
            pass
    params = {
        "step": "4",
        "ticketInputType": "MANUAL",
        "manualJourneyInfo.departureStation.stationName": claim["from_name"],
        "manualJourneyInfo.departureStation.nsrCode": claim["from_nsr"],
        "manualJourneyInfo.arrivalStation.stationName": claim["to_name"],
        "manualJourneyInfo.arrivalStation.nsrCode": claim["to_nsr"],
        "manualJourneyInfo.date": dep_date,
        "manualJourneyInfo.time": claim["dep_local"],
        "departureList": f"{claim['line']}-{claim['dep_utc']}-{claim['final_stop']}",
        "complaintType": "DELAY_OR_CANCELLATION",
        "arrivedAtDestination": "YES",
        "hadExpenses": "NO",
        "manualJourneyInfo.returnJourney.hasReturn": "false",
    }
    if contact_name:
        params["contactInfo.name"] = contact_name
    if contact_email:
        params["contactInfo.email"] = contact_email
    if bank_account:
        params["bankDetails.accountType"] = "NORWEGIAN"
        params["bankDetails.norwegianAccountNumber"] = bank_account
    return f"{CLAIM_FORM}?{urlencode(params)}"
