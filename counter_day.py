import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import select
import subprocess
import sys
from tempfile import TemporaryDirectory

from edition.service import WorkroomHTTPServer, WorkroomRequestHandler
from counter.tables import POLICIES
from workday import check, post


class ReadinessHandler(WorkroomRequestHandler):
    def do_GET(self):
        if self.path == "/health":
            self.write_json(200, {"ready": True})
        else:
            self.write_json(404, {"error": "unknown_operation"})


@contextmanager
def workroom(database, counter=None):
    args = [sys.executable, "-B", "-m", "edition.service", "--database", str(database), "--port", "0"]
    if counter is not None:
        args.extend(["--counter", counter])
    with subprocess.Popen(args, stdout=subprocess.PIPE) as process:
        try:
            readable, _, _ = select.select([process.stdout], [], [], 10)
            if not readable:
                raise RuntimeError("Workroom did not announce its local address")
            banner = process.stdout.readline().decode("utf-8").strip()
            base = banner.removeprefix("Workroom listening at ")
            if not base.startswith("http://127.0.0.1:"):
                raise RuntimeError(f"Unexpected startup line: {banner!r}")
            yield base
        finally:
            if process.poll() is None:
                process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)


def seed(base, *, spare=True):
    lines = ["A", "B", "C", "D"]
    draft = post(
        base, "freeze", title="试读柜台",
        lines=[{"line_id": line, "position": pos, "text": line, "required": line in ("A", "B")}
               for pos, line in enumerate(lines, 1)],
        clips=[{"clip_id": "reading", "source": "take/reading", "available": True, "line_ids": lines}],
    )
    revision = draft["revision"]
    coverage = {"p": ["A", "C"], "q": ["A", "B", "D"]}
    if spare:
        coverage["r"] = ["B"]
    for occurrence, covered in coverage.items():
        post(base, "listen", revision=revision, clip=draft["clips"][0],
             occurrence=occurrence, heard_text="实听留样", line_ids=covered)
    for line in ("A", "B"):
        approval = post(base, "admit", revision=revision, line_id=line, request_no=f"admit-{line}")
        check(approval["approved"], True)
    return revision


def baseline(directory):
    database = directory / "main.sqlite3"
    with workroom(database) as main:
        revision = seed(main)
        issued = [post(main, "issue", revision=revision, line_id=line, request_no=f"issue-{line}")
                  for line in ("A", "B")]
        sealed = post(main, "seal", revision=revision, delivery_no="day")
        check([entry["receipt"] for entry in sealed["entries"]], issued)
        check(len({receipt["occurrence"] for receipt in issued}), 2)
    with workroom(database) as main:
        check(post(main, "delivery", delivery_no="day"), sealed)
    return sealed


def trial(directory):
    main_db, east_db, west_db = (directory / f"{name}.sqlite3" for name in ("main", "east", "west"))
    pair_no = "trial-A"
    with workroom(east_db, "east") as east, workroom(west_db, "west") as west:
        with workroom(main_db) as main:
            revision = seed(main)
            opened = post(main, "counter-pair", revision=revision, line_id="A", pair_no=pair_no,
                          east="p", west="q")
            for side, base in (("east", east), ("west", west)):
                post(base, "counter-load", permit=opened["permits"][side])
            post(main, "issue", status=409, revision=revision, line_id="A", request_no="issue-A")
            b = post(main, "issue", revision=revision, line_id="B", request_no="issue-B")
            check(b["occurrence"], "r")
        west_action = dict(pair_no=pair_no, counter="west", request_no="west-1", outcome="delivered")
        east_receipt = post(east, "counter-handoff", pair_no=pair_no, counter="east",
                            request_no="east-1", outcome="delivered")
        # This response is retained by the verifier only. The main desk gets the replay.
        west_original = post(west, "counter-handoff", **west_action)
    with workroom(west_db, "west") as west:
        west_receipt = post(west, "counter-handoff", **west_action)
        check(west_receipt, west_original)
    with workroom(main_db) as main:
        status = post(main, "counter-status", pair_no=pair_no)
        policy = status["policy"]
        if policy not in ("first_confirmed", "east_after_both"):
            raise AssertionError(f"Unexpected adoption policy: {policy!r}")
        fast = policy == "first_confirmed"
        first_status = 200 if fast else 202
        first = post(main, "counter-reconcile", status=first_status, pair_no=pair_no, receipt=west_receipt)
        check(first["formal"]["occurrence"] if fast else first["formal"], "q" if fast else None)
        c = post(main, "admit", status=200 if fast else 409, revision=revision, line_id="C", request_no="admit-C")
        check(c["approved"], fast)
        optional = []
        if fast:
            c_receipt = post(main, "issue", revision=revision, line_id="C", request_no="issue-C")
            check(c_receipt["occurrence"], "p")
            optional.append(c_receipt)
        final = post(main, "counter-reconcile", pair_no=pair_no, receipt=east_receipt)
        check(final["receipts"], {"east": east_receipt, "west": west_receipt})
        check(final["pending"], [])
        formal = final["formal"]
        check(formal["occurrence"], "q" if fast else "p")
        if fast:
            check(formal, first["formal"])
        check(post(main, "receipt", request_no=formal["request_no"]), formal)
        sealed = post(main, "seal", revision=revision, delivery_no="trial-day")
        check([entry["receipt"] for entry in sealed["entries"]], [formal, b, *optional])
    with workroom(main_db) as main:
        check(post(main, "counter-reconcile", status=first_status, pair_no=pair_no, receipt=west_receipt), first)
        check(post(main, "counter-status", pair_no=pair_no), final)
        check(post(main, "delivery", delivery_no="trial-day"), sealed)
    return {"pair": final, "delivery": sealed}


def main():
    parser = argparse.ArgumentParser(description="Run the reading desk examples")
    parser.add_argument("action", choices=("serve", "baseline", "trial"))
    parser.add_argument("--host", choices=("127.0.0.1",), default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--policy", choices=POLICIES, default=None,
                        help="Fixed adoption policy for the main desk")
    args = parser.parse_args()
    if args.policy is not None:
        # The trial spawns edition.service subprocesses; they resolve the same
        # fixed policy from the inherited environment unless given explicitly.
        os.environ["COUNTER_POLICY"] = args.policy
    if args.action == "serve":
        with WorkroomHTTPServer("workroom.sqlite3", args.port, ReadinessHandler,
                                policy=args.policy) as server:
            print(f"Workroom listening at http://{args.host}:{server.server_port}", flush=True)
            server.serve_forever()
        return
    exercise = baseline if args.action == "baseline" else trial
    with TemporaryDirectory() as directory:
        print(json.dumps(exercise(Path(directory)), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
