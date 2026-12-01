from contextlib import closing
from datetime import datetime
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from ad_rem_daily.__main__ import verify
from ad_rem_daily.modules import install
from ad_rem_daily.snapshot import REQUIRED, import_snapshot
from ad_rem_workflows.builtins import make_registry
from ad_rem_workflows.core import run


def snapshot():
    def rows(gid, values):
        return {"gid":gid,"rows":[{"row":index,"values":row} for index,row in enumerate(values,1)]}
    return {"spreadsheet":"https://docs.google.com/spreadsheets/d/copy/edit",
            "created_at":"2026-12-01T12:00:00Z","modified_at":"2026-11-30T12:00:00Z","timezone":"America/Toronto",
            "sheets":{
        "Stateboard":rows(0,[REQUIRED["Stateboard"],
            ["Open front","ACTIVE","Observed","Vendor","Confirm receipt","Dec 6 hard deadline"],
            ["Closed front","CLOSED","Finished","None","No action"],
            ["Meeting","SCHEDULED","Confirmed","None","Attend","Dec 2 08:30 ET"],
            ["Pending","BLOCKED EXTERNAL","Waiting","Approver","Check response","Dec 4 proposed"]]),
        "Activity Log":rows(1,[REQUIRED["Activity Log"],
            ["2026-11-30","Closed front","source","History must not reactivate it"],
            ["2026-11-30","Open front","source","New evidence"],
            ["2026-11-30","Unknown alias","source","Needs identity review"]]),
        "Daily Tasks":rows(2,[REQUIRED["Daily Tasks"],
            ["2026-11-30","T1","Follow up","Open front","ACTIVE","Reviewer","","","Ask vendor","Dec 6 due"],
            ["2026-11-28","T2","Finished","Closed front","DONE","Reviewer"]]),
    }}


class DailyTest(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name)/"pilot.sqlite"
        self.registry = make_registry()
        install(self.registry)
        self.graph = json.loads((Path(__file__).parent/"templates/daily_state_brief.json").read_text())
        self.graph["nodes"]["recent"]["config"] = {"as_of":"2026-12-01"}

    def get(self):
        return run(self.registry,self.graph,grants=("daily.read",),context=SimpleNamespace(daily_db=self.path))

    def test_snapshot_read_restart_and_missing_fresh_sources(self):
        raw = snapshot()
        self.assertEqual(import_snapshot(self.path,raw),import_snapshot(self.path,raw))
        first = self.get()["outputs"]["brief"]
        self.assertEqual(first,self.get()["outputs"]["brief"])
        self.assertEqual(verify(raw,first)["recalled_tasks"],1)
        self.assertEqual({item["source"] for item in first["source_dependencies"]},{"Gmail","GitHub","Google Calendar"})
        self.assertEqual(first["coverage"]["missing_worksheets"],["Portfolio Strategy"])
        self.assertEqual([event["front"] for event in first["recent_activity"]],["Open front"])
        self.assertEqual(first["omissions"]["history"]["terminal_front_without_verified_dependency"],1)
        self.assertEqual(first["coverage"]["front_states"]["BLOCKED"],1)
        self.assertEqual([item["date"] for item in first["upcoming"]],["2026-12-02","2026-12-06","2026-12-06"])
        self.assertEqual(first["unverified_timing"][0]["date"],"2026-12-04")

    def test_interrupted_import_preserves_prior_snapshot(self):
        raw=snapshot()
        first_id=import_snapshot(self.path,raw)
        broken=snapshot()
        broken["created_at"]="2026-12-01T13:00:00Z"
        broken["sheets"]["Stateboard"]["rows"].append(broken["sheets"]["Stateboard"]["rows"][1])
        with self.assertRaises(sqlite3.IntegrityError):
            import_snapshot(self.path,broken)
        self.assertEqual(self.get()["outputs"]["brief"]["snapshot_id"],first_id)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM daily_snapshot").fetchone()[0],1)

    def test_missing_database_fails_closed(self):
        result=self.get()
        self.assertEqual(result["status"],"failed")
        self.assertEqual(result["outputs"],{})
