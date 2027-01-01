import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from datetime import date
from pathlib import Path

APP_DIR = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP_DIR))

import scan  # noqa: E402

HEADER = (
    "recordedAtTime,lineRef,directionRef,operatingDate,dayOfTheWeek,serviceJourneyId,"
    "datedServiceJourneyId,operatorRef,vehicleMode,extraJourney,journeyCancellation,"
    "stopPointRef,sequenceNr,stopPointName,originName,destinationName,extraCall,"
    "stopCancellation,estimated,aimedArrivalTime,arrivalTime,aimedDepartureTime,"
    "departureTime,dataSource,dataSourceName"
)


def make_csv(rows):
    return "\n".join([HEADER, *rows])


def row(
    jid,
    line,
    seq,
    stop,
    op_date="2026-12-23",
    aim_arr="",
    arr="",
    aim_dep="",
    dep="",
    j_cancel="false",
    s_cancel="false",
):
    return (
        f"2026-12-23 23:00:00 UTC,VYG:Line:{line},0,{op_date},3,{jid},{op_date}:{jid},"
        f"VYG:Operator:VY,rail,false,{j_cancel},NSR:Quay:{seq},{seq},{stop},,,false,"
        f"{s_cancel},false,{aim_arr},{arr},{aim_dep},{dep},VYG,Vygruppen"
    )


TRIP_KL = {
    "name": "Kløfta to Lysaker",
    "from_name": "Kløfta",
    "from_nsr": "NSR:StopPlace:58964",
    "to_name": "Lysaker",
    "to_nsr": "NSR:StopPlace:58856",
    "lines": ["R13", "R13x"],
}


class ScanTests(unittest.TestCase):
    def test_delay_threshold_and_seconds_truncation(self):
        csv_text = make_csv([
            # Exactly 30m59s -> truncated to 30m -> NOT qualifying
            row("J1", "R13", 1, "Kløfta stasjon", aim_dep="2026-12-23 06:14:00 UTC"),
            row("J1", "R13", 2, "Lysaker stasjon", aim_arr="2026-12-23 06:55:00 UTC", arr="2026-12-23 07:25:59 UTC"),
            row("J1", "R13", 3, "Drammen stasjon"),
            # 31m00s -> qualifying (06:44 UTC = 07:44 Oslo CET)
            row("J2", "R13", 1, "Kløfta stasjon", aim_dep="2026-12-23 06:44:00 UTC"),
            row("J2", "R13", 2, "Lysaker stasjon", aim_arr="2026-12-23 07:25:00 UTC", arr="2026-12-23 07:56:00 UTC"),
            row("J2", "R13", 3, "Drammen stasjon"),
        ])
        hits = scan.find_qualifying(scan.group_journeys(csv_text), TRIP_KL)
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["dep_local"], "07:44")
        self.assertEqual(hits[0]["dep_utc"], "2026-12-23T06:44Z")
        self.assertEqual(hits[0]["arr_local"], "08:25")
        self.assertEqual(hits[0]["delay_minutes"], 31)
        self.assertEqual(hits[0]["final_stop"], "Drammen")

    def test_cancellation_with_replacement_and_no_later_train(self):
        csv_text = make_csv([
            # Cancelled 07:14 Oslo (06:14 UTC), next train arrives 32 min after aimed 07:55 Oslo -> qualifies
            row("C1", "R13", 1, "Kløfta stasjon", aim_dep="2026-12-23 06:14:00 UTC", j_cancel="TRUE"),
            row("C1", "R13", 2, "Lysaker stasjon", aim_arr="2026-12-23 06:55:00 UTC", j_cancel="TRUE"),
            row("N1", "R13", 1, "Kløfta stasjon", aim_dep="2026-12-23 06:44:00 UTC"),
            row("N1", "R13", 2, "Lysaker stasjon", aim_arr="2026-12-23 07:25:00 UTC", arr="2026-12-23 07:27:00 UTC"),
            # Cancelled 00:14 Oslo next day (23:14 UTC) with no later train -> qualifies with delay_minutes=None
            row("C2", "R13", 1, "Kløfta stasjon", aim_dep="2026-12-23 23:14:00 UTC", s_cancel="true"),
            row("C2", "R13", 2, "Lysaker stasjon", aim_arr="2026-12-23 23:55:00 UTC", s_cancel="true"),
        ])
        hits = scan.find_qualifying(scan.group_journeys(csv_text), TRIP_KL)
        by_dep = {h["dep_local"]: h for h in hits}
        self.assertEqual(set(by_dep), {"07:14", "00:14"})
        self.assertEqual(by_dep["07:14"]["delay_minutes"], 32)
        self.assertIn("Replacement R13 07:44", by_dep["07:14"]["note"])
        self.assertIsNone(by_dep["00:14"]["delay_minutes"])
        self.assertEqual(by_dep["00:14"]["note"], "No later train that day")

    def test_partial_cancellation_notes(self):
        csv_text = make_csv([
            # Short-turned: Lysaker ran, cancelled from Kløfta to Dal
            row("P1", "R13", 1, "Lysaker stasjon", aim_dep="2026-12-23 15:31:00 UTC"),
            row("P1", "R13", 2, "Kløfta stasjon", aim_arr="2026-12-23 16:11:00 UTC", aim_dep="2026-12-23 16:14:00 UTC", s_cancel="true"),
            row("P1", "R13", 3, "Dal stasjon", aim_arr="2026-12-23 16:37:00 UTC", s_cancel="true"),
            row("P2", "R13", 1, "Lysaker stasjon", aim_dep="2026-12-23 16:01:00 UTC"),
            row("P2", "R13", 2, "Kløfta stasjon", aim_arr="2026-12-23 16:41:00 UTC", arr="2026-12-23 16:43:00 UTC", aim_dep="2026-12-23 16:44:00 UTC"),
            row("P2", "R13", 3, "Dal stasjon", aim_arr="2026-12-23 17:07:00 UTC", arr="2026-12-23 17:10:00 UTC"),
            # Started late: cancelled Dal..Kløfta, ran to Lysaker
            row("H1", "R13", 1, "Dal stasjon", aim_dep="2026-12-23 05:54:00 UTC", s_cancel="true"),
            row("H1", "R13", 2, "Kløfta stasjon", aim_arr="2026-12-23 06:14:00 UTC", aim_dep="2026-12-23 06:14:00 UTC", s_cancel="true"),
            row("H1", "R13", 3, "Lysaker stasjon", aim_arr="2026-12-23 06:55:00 UTC"),
            row("H2", "R13", 1, "Dal stasjon", aim_dep="2026-12-23 06:24:00 UTC"),
            row("H2", "R13", 2, "Kløfta stasjon", aim_arr="2026-12-23 06:44:00 UTC", aim_dep="2026-12-23 06:44:00 UTC"),
            row("H2", "R13", 3, "Lysaker stasjon", aim_arr="2026-12-23 07:25:00 UTC", arr="2026-12-23 07:27:00 UTC"),
        ])
        journeys = scan.group_journeys(csv_text)
        trip_ly_dal = {
            "name": "Lysaker to Dal",
            "from_name": "Lysaker",
            "from_nsr": "NSR:StopPlace:58856",
            "to_name": "Dal",
            "to_nsr": "NSR:StopPlace:59647",
            "lines": ["R13"],
        }
        hits_tail = scan.find_qualifying(journeys, trip_ly_dal)
        self.assertEqual(len(hits_tail), 1)
        self.assertTrue(hits_tail[0]["note"].startswith("Cancelled from Kløfta · Replacement R13 17:01"), hits_tail[0]["note"])

        hits_head = scan.find_qualifying(journeys, TRIP_KL)
        self.assertEqual(len(hits_head), 1)
        self.assertTrue(hits_head[0]["note"].startswith("Cancelled to Kløfta · Replacement R13 07:44"), hits_head[0]["note"])

    def test_empty_lines_matches_all_vy_lines_and_skips_bad_rows(self):
        csv_text = make_csv([
            row("BAD", "R13", "not-an-int", "Kløfta stasjon", aim_dep="not-a-time"),
            row("J3", "RE30", 1, "Kløfta stasjon", aim_dep="2026-12-23 10:00:00 UTC"),
            row("J3", "RE30", 2, "Lysaker stasjon", aim_arr="2026-12-23 10:40:00 UTC", arr="2026-12-23 11:20:00 UTC"),
        ])
        trip_any = {**TRIP_KL, "lines": []}
        hits = scan.find_qualifying(scan.group_journeys(csv_text), trip_any)
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["line"], "RE30")
        self.assertEqual(hits[0]["dep_local"], "11:00")
        self.assertEqual(hits[0]["delay_minutes"], 40)

    def test_dst_spring_forward_summer_cest_and_overnight_claim_url(self):
        # 2026-03-29 00:50 UTC (01:50 CET) -> 01:20 UTC (03:20 CEST) = 30 elapsed min
        t1 = scan.local_time("2026-03-29 00:50:00 UTC")
        t2 = scan.local_time("2026-03-29 01:20:00 UTC")
        self.assertEqual(t1.strftime("%H:%M"), "01:50")
        self.assertEqual(t2.strftime("%H:%M"), "03:20")
        self.assertEqual(scan.minutes_between(t2, t1), 30)
        # Summer CEST (+2h)
        self.assertEqual(scan.local_time("2026-07-15 13:00:00 UTC").strftime("%H:%M"), "15:00")

        url = scan.claim_url(
            {
                "from_name": "Oslo S",
                "from_nsr": "NSR:StopPlace:59872",
                "to_name": "Kløfta",
                "to_nsr": "NSR:StopPlace:58964",
                "operating_date": "2026-12-23",
                "dep_local": "00:14",
                "dep_utc": "2026-12-23T23:14Z",
                "line": "R13",
                "final_stop": "Dal",
            },
            contact_name="Ola Nordmann",
            contact_email="ola@example.no",
            bank_account="12345678901",
        )
        self.assertIn("ticketInputType=MANUAL", url)
        self.assertIn("manualJourneyInfo.date=2026-12-24", url)
        self.assertIn("departureList=R13-2026-12-23T23%3A14Z-Dal", url)
        self.assertIn("bankDetails.accountType=NORWEGIAN", url)
        self.assertIn("bankDetails.norwegianAccountNumber=12345678901", url)


class AppApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        Path(cls.tmp.name, "options.json").write_text(json.dumps({"pass_price": 2400, "trips": []}))
        os.environ["DATA_DIR"] = cls.tmp.name
        import main  # noqa: E402

        cls.main = main
        cls.srv = main.ThreadingHTTPServer(("127.0.0.1", 0), main.Handler)
        cls.port = cls.srv.server_address[1]
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()
        cls.main.db.close()
        cls.tmp.cleanup()

    def get(self, path):
        with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/{path}") as r:
            return r.status, r.read()

    def post(self, path, body):
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/{path}",
            json.dumps(body).encode(),
            {"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req) as r:
            return r.status, json.loads(r.read())

    def test_validation_and_notify_not_lost_when_unset(self):
        # Invalid notify service rejected
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self.post("api/settings", {"scan_time": "08:00", "pass_price": 0, "notify_service": "../bad", "trips": []})
        self.assertEqual(ctx.exception.code, 400)

        # Insert unclaimed claim while notify_service is empty -> notified MUST stay 0
        with self.main.db_lock:
            with self.main.db:
                self.main.db.execute(
                    "INSERT INTO claims (key,trip,from_name,from_nsr,to_name,to_nsr,line,operating_date,dep_local,dep_utc,arr_local,final_stop,kind,delay_minutes,note) "
                    "VALUES ('k1','Kløfta to Lysaker','Kløfta','NSR:StopPlace:58964','Lysaker','NSR:StopPlace:58856','R13','2026-12-23','07:44','2026-12-23T06:44Z','08:25','Drammen','delay',45,'')"
                )
                self.main.db.execute(
                    "INSERT INTO claims (key,trip,from_name,from_nsr,to_name,to_nsr,line,operating_date,dep_local,dep_utc,arr_local,final_stop,kind,delay_minutes,note) "
                    "VALUES ('k2','Kløfta to Lysaker','Kløfta','NSR:StopPlace:58964','Lysaker','NSR:StopPlace:58856','R13','2026-12-22','16:14','2026-12-22T15:14Z','16:55','Drammen','cancelled',62,'Repl')"
                )
        self.main.notify_new_claims()
        row_k1 = self.main.db.execute("SELECT id, notified FROM claims WHERE key = 'k1'").fetchone()
        self.assertEqual(row_k1["notified"], 0)

        # Submit k1 -> sets submitted_at; unknown id -> 404; negative paid -> 400
        self.post(f"api/claims/{row_k1['id']}", {"status": "submitted", "case_number": "VY-999", "paid_nok": ""})
        sub = self.main.db.execute("SELECT submitted_at, case_number FROM claims WHERE id = ?", (row_k1["id"],)).fetchone()
        self.assertTrue(sub["submitted_at"])
        self.assertEqual(sub["case_number"], "VY-999")

        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self.post("api/claims/99999", {"status": "ignored"})
        self.assertEqual(ctx.exception.code, 404)

        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self.post(f"api/claims/{row_k1['id']}", {"status": "paid", "paid_nok": -5})
        self.assertEqual(ctx.exception.code, 400)

        # Search by claim ID
        _, raw = self.get("api/claims?status=all&q=VY-999")
        found = json.loads(raw)
        self.assertEqual(found["total"], 1)
        self.assertEqual(found["claims"][0]["case_number"], "VY-999")

        # Bulk ignore k2
        row_k2 = self.main.db.execute("SELECT id FROM claims WHERE key = 'k2'").fetchone()
        _, bulk = self.post("api/claims/bulk-ignore", {"ids": [row_k2["id"]]})
        self.assertEqual(bulk["updated"], 1)

        # CSV export & departure-hour stats
        status, csv_bytes = self.get("api/claims.csv")
        self.assertEqual(status, 200)
        self.assertIn("VY-999", csv_bytes.decode("utf-8"))

        _, stats_raw = self.get("api/stats")
        stats = json.loads(stats_raw)
        self.assertEqual([h["hour"] for h in stats["by_hour"]], ["07:00", "16:00"])

        # Reset claims history preserves settings and clears claims
        _, reset_res = self.post("api/claims/reset", {})
        self.assertEqual(reset_res["deleted"], 2)
        _, after_raw = self.get("api/claims?status=all")
        self.assertEqual(json.loads(after_raw)["total"], 0)
        _, settings_raw = self.get("api/settings")
        self.assertEqual(json.loads(settings_raw)["settings"]["pass_price"], 2400)

    def test_v1_to_v2_utc_migration(self):
        # Test migration directly on the shared DB using a temporary row and cleaning up
        with self.main.db_lock:
            with self.main.db:
                self.main.db.execute("DELETE FROM claims WHERE key = 'mig1'")
                self.main.db.execute(
                    "INSERT INTO claims (key,trip,from_name,from_nsr,to_name,to_nsr,line,operating_date,dep_local,dep_utc,arr_local,final_stop,kind,delay_minutes,note,status) "
                    "VALUES ('mig1','Oslo S to Kråkstad','Oslo S','NSR:StopPlace:59872','Kråkstad','NSR:StopPlace:60016','R22','2026-12-23','15:29','2026-12-23T14:29Z','15:48','Mysen','cancelled',89,'Replacement R22 17:00 from Oslo S','submitted')"
                )
        try:
            with self.main.db_lock:
                with self.main.db:
                    self.main.migrate_v1_utc_timestamps()
                row_m = self.main.db.execute(
                    "SELECT dep_local, dep_utc, arr_local, note, status FROM claims WHERE key = 'mig1'"
                ).fetchone()
            self.assertEqual(row_m["dep_local"], "16:29")
            self.assertEqual(row_m["dep_utc"], "2026-12-23T15:29Z")
            self.assertEqual(row_m["arr_local"], "16:48")
            self.assertEqual(row_m["note"], "Replacement R22 18:00 from Oslo S")
            self.assertEqual(row_m["status"], "submitted")
        finally:
            with self.main.db_lock:
                with self.main.db:
                    self.main.db.execute("DELETE FROM claims WHERE key = 'mig1'")

    def test_multi_leg_same_train_grouping_and_switching(self):
        csv_text = make_csv([
            row("T99", "R13", 1, "Lysaker stasjon", aim_dep="2026-12-23 15:31:00 UTC"),
            row("T99", "R13", 2, "Kløfta stasjon", aim_arr="2026-12-23 16:11:00 UTC", arr="2026-12-23 16:51:00 UTC", aim_dep="2026-12-23 16:14:00 UTC"),
            row("T99", "R13", 3, "Dal stasjon", aim_arr="2026-12-23 16:37:00 UTC", arr="2026-12-23 17:19:00 UTC"),
        ])
        orig_fetch = scan.fetch_day
        orig_notify = self.main.notify
        self.main.notify = lambda *a, **kw: False
        scan.fetch_day = lambda d: csv_text if d == date(2026, 12, 23) else None
        try:
            self.post("api/settings", {
                "scan_time": "08:00",
                "pass_price": 2400,
                "trips": [
                    {"name": "Lysaker to Kløfta", "from_name": "Lysaker", "from_nsr": "NSR:StopPlace:58856", "to_name": "Kløfta", "to_nsr": "NSR:StopPlace:58964", "lines": ["R13"]},
                    {"name": "Kløfta to Dal", "from_name": "Kløfta", "from_nsr": "NSR:StopPlace:58964", "to_name": "Dal", "to_nsr": "NSR:StopPlace:59647", "lines": ["R13"]},
                ],
            })
            _, days_loaded, added = self.main.scan_days([date(2026, 12, 23)], notify_after=False, update_cursor=False)
            self.assertEqual(days_loaded, 1)
            self.assertEqual(added, 1)

            # Should appear as ONE card with 2 legs, matching primary route first
            _, raw = self.get("api/claims?status=all")
            data = json.loads(raw)
            self.assertEqual(data["total"], 1)
            claim = data["claims"][0]
            self.assertEqual(claim["from_name"], "Lysaker")
            self.assertEqual(claim["to_name"], "Kløfta")
            self.assertEqual(claim["delay_minutes"], 40)
            self.assertEqual(len(claim["legs"]), 2)
            self.assertIn("Dal", data["filters"]["stations"])

            # Station filter for secondary leg station ("Dal") still finds the grouped train
            _, dal_raw = self.get("api/claims?status=all&station=Dal")
            self.assertEqual(json.loads(dal_raw)["total"], 1)

            # Switch active leg to index 1 (Kløfta -> Dal)
            self.post(f"api/claims/{claim['id']}", {
                "status": "unclaimed",
                "case_number": "",
                "paid_nok": "",
                "leg_index": 1,
            })
            _, after_raw = self.get("api/claims?status=all")
            switched = json.loads(after_raw)["claims"][0]
            self.assertEqual(switched["from_name"], "Kløfta")
            self.assertEqual(switched["to_name"], "Dal")
            self.assertEqual(switched["delay_minutes"], 42)
            self.assertIn("manualJourneyInfo.arrivalStation.stationName=Dal", switched["claim_url"])

            # Rescanning does not duplicate or reset chosen leg
            _, _, added2 = self.main.scan_days([date(2026, 12, 23)], notify_after=False, update_cursor=False)
            self.assertEqual(added2, 0)
            _, after2 = self.get("api/claims?status=all")
            self.assertEqual(json.loads(after2)["claims"][0]["to_name"], "Dal")

            # v2 -> v3 migration consolidates legacy split keys into 1 row with 2 legs
            self.post("api/claims/reset", {})
            with self.main.db_lock:
                with self.main.db:
                    self.main.db.execute(
                        "INSERT INTO claims (key,trip,from_name,from_nsr,to_name,to_nsr,line,operating_date,dep_local,dep_utc,arr_local,final_stop,kind,delay_minutes,note,status) "
                        "VALUES ('2026-12-23:J_DUP|Lysaker|Kløfta','Lysaker to Kløfta','Lysaker','NSR:StopPlace:58856','Kløfta','NSR:StopPlace:58964','R13','2026-12-23','16:31','2026-12-23T15:31Z','17:11','Dal','delay',40,'','unclaimed')"
                    )
                    self.main.db.execute(
                        "INSERT INTO claims (key,trip,from_name,from_nsr,to_name,to_nsr,line,operating_date,dep_local,dep_utc,arr_local,final_stop,kind,delay_minutes,note,status) "
                        "VALUES ('2026-12-23:J_DUP|Kløfta|Dal','Kløfta to Dal','Kløfta','NSR:StopPlace:58964','Dal','NSR:StopPlace:59647','R13','2026-12-23','17:14','2026-12-23T16:14Z','17:37','Dal','delay',42,'','submitted')"
                    )
                    self.main.migrate_v2_group_by_train()
            _, mig_raw = self.get("api/claims?status=all")
            mig = json.loads(mig_raw)
            self.assertEqual(mig["total"], 1)
            self.assertEqual(mig["claims"][0]["status"], "submitted")
            self.assertEqual(mig["claims"][0]["to_name"], "Dal")
            self.assertEqual(len(mig["claims"][0]["legs"]), 2)
        finally:
            scan.fetch_day = orig_fetch
            self.main.notify = orig_notify
            self.post("api/claims/reset", {})

    def test_frontend_assets_and_js_syntax(self):
        js = (APP_DIR / "static" / "app.js").read_text()
        for path, mime in [("/", "text/html"), ("/styles.css", "text/css"), ("/app.js", "application/javascript")]:
            with urllib.request.urlopen(f"http://127.0.0.1:{self.port}{path}") as r:
                self.assertEqual(r.status, 200)
                self.assertIn(mime, r.headers.get("Content-Type", ""))
                self.assertEqual(r.headers.get("Cache-Control"), "no-cache")
        try:
            proc = subprocess.run(["node", "--check"], input=js, text=True, capture_output=True)
        except FileNotFoundError:
            self.skipTest("node not installed")
        self.assertEqual(proc.returncode, 0, proc.stderr)


if __name__ == "__main__":
    unittest.main()
