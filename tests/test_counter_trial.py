"""Regression coverage for the dual-counter trial (COUNTER_TRIAL.md).

These tests drive real HTTP servers in threads against temporary SQLite files:
one main desk plus east/west counter cabinets, under each fixed adoption policy.
"""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

from edition.service import WorkroomHTTPServer, WorkroomRequestHandler


class QuietHandler(WorkroomRequestHandler):
    def log_message(self, format, *args):
        pass


class Cabinet:
    def __init__(self, database, *, counter=None, policy=None):
        self.database = Path(database)
        self.server = WorkroomHTTPServer(
            str(self.database), 0, QuietHandler, counter=counter, policy=policy,
        )
        self.thread = Thread(
            target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True,
        )
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        self.closed = False

    def call(self, operation, payload):
        request = Request(
            f"{self.base}/{operation}",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            response = build_opener(ProxyHandler({})).open(request, timeout=12)
        except HTTPError as error:
            response = error
        with response:
            return response.code, json.load(response)

    def post(self, operation, expected=200, **payload):
        status, result = self.call(operation, payload)
        if status != expected:
            raise AssertionError(f"Expected status {expected}, received {status}: {result}")
        return result

    def close(self):
        if self.closed:
            return
        self.closed = True
        self.server.shutdown()
        self.thread.join(timeout=5)
        self.server.server_close()


def seed_workroom(cabinet, *, spare=True, admit_prefix=""):
    lines = ["A", "B", "C", "D"]
    draft = cabinet.post(
        "freeze", title="试读柜台",
        lines=[{"line_id": line, "position": pos, "text": line,
                "required": line in ("A", "B")}
               for pos, line in enumerate(lines, 1)],
        clips=[{"clip_id": "reading", "source": "take/reading", "available": True,
                "line_ids": lines}],
    )
    revision = draft["revision"]
    coverage = {"p": ["A", "C"], "q": ["A", "B", "D"]}
    if spare:
        coverage["r"] = ["B"]
    for occurrence, covered in coverage.items():
        cabinet.post(
            "listen", revision=revision, clip=draft["clips"][0],
            occurrence=occurrence, heard_text="实听留样", line_ids=covered,
        )
    for line in ("A", "B"):
        request_no = f"admit-{line}" if not admit_prefix else f"admit-{line}-{admit_prefix}"
        approval = cabinet.post(
            "admit", revision=revision, line_id=line, request_no=request_no,
        )
        assert approval["approved"] is True
    return revision


class CounterTrialTestCase(unittest.TestCase):
    policy = "first_confirmed"

    def setUp(self):
        self.directory = self.enterContext(TemporaryDirectory())
        root = Path(self.directory)
        self.main_db = root / "main.sqlite3"
        self.east_db = root / "east.sqlite3"
        self.west_db = root / "west.sqlite3"
        self.cabinets = []
        self.main = self._cabinet(self.main_db, policy=self.policy)
        self.east = self._cabinet(self.east_db, counter="east")
        self.west = self._cabinet(self.west_db, counter="west")

    def _cabinet(self, database, **kwargs):
        cabinet = Cabinet(database, **kwargs)
        self.cabinets.append(cabinet)
        return cabinet

    def tearDown(self):
        for cabinet in reversed(self.cabinets):
            cabinet.close()

    def restart_main(self):
        self.main.close()
        self.main = self._cabinet(self.main_db, policy=self.policy)

    def restart_west(self):
        self.west.close()
        self.west = self._cabinet(self.west_db, counter="west")

    def seed(self, *, spare=True, admit_prefix=""):
        return seed_workroom(self.main, spare=spare, admit_prefix=admit_prefix)

    def open_group(self, revision, pair_no="trial-A", east="p", west="q"):
        opened = self.main.post(
            "counter-pair", revision=revision, line_id="A", pair_no=pair_no,
            east=east, west=west,
        )
        self.east.post("counter-load", permit=opened["permits"]["east"])
        self.west.post("counter-load", permit=opened["permits"]["west"])
        return opened

    def test_fast_policy_west_first_adopts_q_and_c_takes_p(self):
        if self.policy != "first_confirmed":
            self.skipTest("first_confirmed-only scenario")
        revision = self.seed()
        pair_no = "trial-A"
        self.open_group(revision, pair_no)
        # The grouped line cannot be ordinarily first-signed while undecided.
        self.main.post("issue", 409, revision=revision, line_id="A", request_no="issue-A")
        b = self.main.post("issue", revision=revision, line_id="B", request_no="issue-B")
        self.assertEqual(b["occurrence"], "r")

        west_action = dict(pair_no=pair_no, counter="west", request_no="west-1",
                           outcome="delivered")
        east_receipt = self.east.post(
            "counter-handoff", pair_no=pair_no, counter="east",
            request_no="east-1", outcome="delivered",
        )
        west_original = self.west.post("counter-handoff", **west_action)

        first = self.main.post(
            "counter-reconcile", 200, pair_no=pair_no, receipt=west_original,
        )
        self.assertEqual(first["policy"], "first_confirmed")
        self.assertEqual(first["formal"]["occurrence"], "q")
        self.assertEqual(first["pending"], ["east"])
        # C is admitted and signs with the released east occurrence p.
        c_admit = self.main.post("admit", revision=revision, line_id="C", request_no="admit-C")
        self.assertTrue(c_admit["approved"])
        c_receipt = self.main.post(
            "issue", revision=revision, line_id="C", request_no="issue-C",
        )
        self.assertEqual(c_receipt["occurrence"], "p")

        final = self.main.post(
            "counter-reconcile", pair_no=pair_no, receipt=east_receipt,
        )
        self.assertEqual(final["receipts"], {"east": east_receipt, "west": west_original})
        self.assertEqual(final["pending"], [])
        self.assertEqual(final["formal"]["occurrence"], "q")
        self.assertEqual(final["formal"], first["formal"])
        self.assertEqual(
            self.main.post("receipt", request_no=final["formal"]["request_no"]),
            final["formal"],
        )
        sealed = self.main.post(
            "seal", revision=revision, delivery_no="trial-day",
        )
        self.assertEqual(
            [entry["receipt"] for entry in sealed["entries"]],
            [final["formal"], b, c_receipt],
        )

        # Restart the main desk: the first reconcile replays its status/snapshot.
        self.restart_main()
        replayed = self.main.post(
            "counter-reconcile", 200, pair_no=pair_no, receipt=west_original,
        )
        self.assertEqual(replayed, first)
        self.assertEqual(self.main.post("counter-status", pair_no=pair_no), final)
        self.assertEqual(
            self.main.post("delivery", delivery_no="trial-day"), sealed,
        )

    def test_counter_restart_replays_permit_and_original(self):
        revision = self.seed()
        opened = self.open_group(revision)
        west_permit = opened["permits"]["west"]
        action = dict(pair_no="trial-A", counter="west", request_no="west-1",
                      outcome="delivered")
        original = self.west.post("counter-handoff", **action)
        self.restart_west()
        # Re-delivering the original permit replays the installed result.
        self.assertEqual(
            self.west.post("counter-load", permit=west_permit),
            {"pair_no": "trial-A", "counter": "west"},
        )
        # Same original number and parameters replay the cabinet original.
        self.assertEqual(self.west.post("counter-handoff", **action), original)
        # A changed parameter under the same original number is a conflict.
        self.west.post("counter-handoff", 409, pair_no="trial-A", counter="west",
                       request_no="west-1", outcome="not_delivered")

    def test_east_after_both_west_first_returns_202_and_blocks_c(self):
        if self.policy != "east_after_both":
            self.skipTest("east_after_both-only scenario")
        revision = self.seed()
        pair_no = "trial-A"
        self.open_group(revision, pair_no)
        self.main.post("issue", revision=revision, line_id="B", request_no="issue-B")
        west_receipt = self.west.post(
            "counter-handoff", pair_no=pair_no, counter="west",
            request_no="west-1", outcome="delivered",
        )
        east_receipt = self.east.post(
            "counter-handoff", pair_no=pair_no, counter="east",
            request_no="east-1", outcome="delivered",
        )

        first = self.main.post(
            "counter-reconcile", 202, pair_no=pair_no, receipt=west_receipt,
        )
        self.assertEqual(first["policy"], "east_after_both")
        self.assertIsNone(first["formal"])
        self.assertEqual(first["pending"], ["east"])
        # While east is unknown, p stays reserved: C cannot get an independent basis.
        refused = self.main.call(
            "admit", {"revision": revision, "line_id": "C", "request_no": "admit-C"},
        )
        self.assertEqual(refused[0], 409, refused)
        self.assertEqual(refused[1]["error"], "no_independent_basis")

        final = self.main.post(
            "counter-reconcile", 200, pair_no=pair_no, receipt=east_receipt,
        )
        self.assertEqual(final["pending"], [])
        self.assertEqual(final["formal"]["occurrence"], "p")  # east priority
        sealed = self.main.post("seal", revision=revision, delivery_no="slow-day")
        self.assertEqual(
            [(entry["line_id"], entry["receipt"]["occurrence"]) for entry in sealed["entries"]],
            [("A", "p"), ("B", "r")],
        )
        # The 202 response is replayed verbatim after restart.
        self.restart_main()
        self.assertEqual(
            self.main.post("counter-reconcile", 202, pair_no=pair_no, receipt=west_receipt),
            first,
        )
        self.assertEqual(self.main.post("counter-status", pair_no=pair_no)["formal"],
                         final["formal"])

    def test_east_after_both_east_first_releases_west_occurrence_q(self):
        if self.policy != "east_after_both":
            self.skipTest("east_after_both-only release rule")
        revision = self.seed()
        pair_no = "pair-east-first"
        self.open_group(revision, pair_no)
        self.main.post("issue", revision=revision, line_id="B", request_no="issue-B")
        east_receipt = self.east.post(
            "counter-handoff", pair_no=pair_no, counter="east",
            request_no="east-1", outcome="delivered",
        )
        # East verified first -> 202 but q is returned to ordinary use.
        first = self.main.post(
            "counter-reconcile", 202, pair_no=pair_no, receipt=east_receipt,
        )
        self.assertIsNone(first["formal"])
        self.assertTrue(self.main.post(
            "admit", revision=revision, line_id="D", request_no="admit-D",
        )["approved"])
        d_receipt = self.main.post(
            "issue", revision=revision, line_id="D", request_no="issue-D",
        )
        self.assertEqual(d_receipt["occurrence"], "q")
        # West still completes its real trial from the loaded original permit.
        west_receipt = self.west.post(
            "counter-handoff", pair_no=pair_no, counter="west",
            request_no="west-1", outcome="delivered",
        )
        final = self.main.post(
            "counter-reconcile", pair_no=pair_no, receipt=west_receipt,
        )
        self.assertEqual(final["formal"]["occurrence"], "p")
        self.assertEqual(final["receipts"]["west"], west_receipt)

    def test_both_not_delivered_restores_ordinary_first_signing(self):
        revision = self.seed()
        pair_no = "pair-failed"
        opened = self.main.post(
            "counter-pair", revision=revision, line_id="A", pair_no=pair_no,
            east="p", west="q",
        )
        self.east.post("counter-load", permit=opened["permits"]["east"])
        west_permit = opened["permits"]["west"]
        self.west.post("counter-load", permit=west_permit)
        self.main.post("issue", revision=revision, line_id="B", request_no="issue-B")

        east_action = dict(pair_no=pair_no, counter="east", request_no="east-seal",
                           outcome="not_delivered")
        west_action = dict(pair_no=pair_no, counter="west", request_no="west-seal",
                           outcome="not_delivered")
        east_nd = self.east.post("counter-handoff", **east_action)
        west_nd = self.west.post("counter-handoff", **west_action)

        # West restarts: original permit reloads, original number replays, and a
        # new request number trying a delivery after the seal is refused.
        self.restart_west()
        self.assertEqual(self.west.post("counter-load", permit=west_permit),
                         {"pair_no": pair_no, "counter": "west"})
        self.assertEqual(self.west.post("counter-handoff", **west_action), west_nd)
        self.west.post("counter-handoff", 409, pair_no=pair_no, counter="west",
                       request_no="west-again", outcome="delivered")

        r1 = self.main.post("counter-reconcile", 202, pair_no=pair_no, receipt=east_nd)
        self.assertIsNone(r1["formal"])
        self.assertEqual(r1["pending"], ["west"])
        r2 = self.main.post("counter-reconcile", 200, pair_no=pair_no, receipt=west_nd)
        self.assertIsNone(r2["formal"])
        self.assertEqual(r2["pending"], [])

        # A is back in the ordinary flow and gets p by stable traversal.
        a_receipt = self.main.post(
            "issue", revision=revision, line_id="A", request_no="issue-A-resume",
        )
        self.assertEqual(a_receipt["occurrence"], "p")
        sealed = self.main.post("seal", revision=revision, delivery_no="failed-day")
        self.assertEqual(
            [(entry["line_id"], entry["receipt"]["request_no"]) for entry in sealed["entries"]],
            [("A", "issue-A-resume"), ("B", "issue-B")],
        )

    def test_open_qualification_and_conflict_errors(self):
        revision = self.seed()
        opened = self.main.post(
            "counter-pair", revision=revision, line_id="A", pair_no="edge-1",
            east="p", west="q",
        )
        permits = opened["permits"]
        # Same original number + same parameters replays the same credentials.
        self.assertEqual(
            self.main.post("counter-pair", revision=revision, line_id="A", pair_no="edge-1",
                            east="p", west="q"),
            opened,
        )
        # Same original number with changed parameters -> 409.
        self.main.post("counter-pair", 409, revision=revision, line_id="A",
                        pair_no="edge-1", east="p", west="r")
        # One group per revision.
        self.main.post("counter-pair", 409, revision=revision, line_id="B",
                        pair_no="edge-2", east="r", west="q")
        # Unadmitted line.
        self.main.post("counter-pair", 409, revision=revision, line_id="D",
                        pair_no="edge-d", east="p", west="q")
        # Unknown references -> 404 (revision and line checks precede the
        # one-group-per-revision rule).
        self.main.post("counter-pair", 404, revision=revision + 100, line_id="A",
                        pair_no="edge-x", east="p", west="q")
        self.main.post("counter-pair", 404, revision=revision, line_id="ghost-line",
                        pair_no="edge-x2", east="p", west="q")

        # Occurrence-level checks run on a fresh revision without a group yet.
        revision2 = self.seed(admit_prefix="occ")
        self.main.post("counter-pair", 404, revision=revision2, line_id="A",
                        pair_no="edge-x3", east="missing-occ", west="q")
        # Coverage failure -> 400; duplicate occurrence -> 409.
        self.main.post("counter-pair", 400, revision=revision2, line_id="A",
                        pair_no="edge-cov", east="r", west="q")
        self.main.post("counter-pair", 409, revision=revision2, line_id="A",
                        pair_no="edge-dup", east="p", west="p")

        # Counter role enforcement and unknown loaded reference.
        self.east.post("counter-load", 409, permit=permits["west"])
        self.east.post("counter-load", permit=permits["east"])
        self.east.post("counter-handoff", 409, pair_no="edge-1", counter="west",
                        request_no="x", outcome="delivered")
        self.east.post("counter-handoff", 404, pair_no="ghost", counter="east",
                        request_no="x", outcome="delivered")
        # Main desk unknown group and forged receipt.
        self.main.post("counter-status", 404, pair_no="ghost-main")
        forged = {"pair_no": "edge-1", "counter": "east", "request_no": "forged",
                  "revision": revision, "line_id": "A", "occurrence": "q",
                  "outcome": "delivered"}
        self.main.post("counter-reconcile", 409, pair_no="edge-1", receipt=forged)
        self.main.post("counter-reconcile", 400, pair_no="edge-1",
                        receipt={"pair_no": "edge-1"})

    def test_spare_missing_open_conflict_keeps_ordinary_pair_signing(self):
        revision = self.seed(spare=False)
        refused = self.main.call(
            "counter-pair",
            {"revision": revision, "line_id": "A", "pair_no": "pair-a",
             "east": "p", "west": "q"},
        )
        self.assertEqual(refused[0], 409, refused)
        self.assertEqual(refused[1]["error"], "no_independent_basis")
        a = self.main.post("issue", revision=revision, line_id="A", request_no="a-issue")
        b = self.main.post("issue", revision=revision, line_id="B", request_no="b-issue")
        self.assertEqual((a["occurrence"], b["occurrence"]), ("p", "q"))

    def test_single_shared_server_drives_both_cabinets(self):
        # The stock WorkroomTestCase fixture runs one role-less server/DB; both
        # cabinet credentials and handoffs must coexist keyed by (pair, cabinet).
        shared = self._cabinet(Path(self.directory) / "shared.sqlite3", policy=self.policy)
        revision = seed_workroom(shared)
        opened = shared.post(
            "counter-pair", revision=revision, line_id="A", pair_no="shared-g",
            east="p", west="q",
        )
        shared.post("counter-load", permit=opened["permits"]["east"])
        shared.post("counter-load", permit=opened["permits"]["west"])
        east_receipt = shared.post(
            "counter-handoff", pair_no="shared-g", counter="east",
            request_no="e1", outcome="delivered",
        )
        west_receipt = shared.post(
            "counter-handoff", pair_no="shared-g", counter="west",
            request_no="w1", outcome="delivered",
        )
        code1, first = shared.call(
            "counter-reconcile", {"pair_no": "shared-g", "receipt": west_receipt},
        )
        self.assertIn(code1, (200, 202))
        code2, final = shared.call(
            "counter-reconcile", {"pair_no": "shared-g", "receipt": east_receipt},
        )
        self.assertEqual(code2, 200)
        self.assertEqual(final["receipts"], {"east": east_receipt, "west": west_receipt})
        self.assertEqual(final["pending"], [])
        self.assertEqual(final["policy"], self.policy)
        # Re-delivering either original permit still replays its load result.
        self.assertEqual(
            shared.post("counter-load", permit=opened["permits"]["east"]),
            {"pair_no": "shared-g", "counter": "east"},
        )
        self.assertEqual(
            shared.post("counter-load", permit=opened["permits"]["west"]),
            {"pair_no": "shared-g", "counter": "west"},
        )


class EastAfterBothCounterTests(CounterTrialTestCase):
    policy = "east_after_both"


if __name__ == "__main__":
    unittest.main()
