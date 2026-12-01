"""Counter-cabinet endpoints: install a permit and seal one terminal original."""

import sqlite3

from contracts import BusinessError, identifier, object_fields
from counter.credentials import parse_permit
from counter.tables import (
    CABINETS, OUTCOMES, CounterHandoff,
    find_counter_load, find_handoff, find_handoff_by_request_no,
    insert_counter_load, insert_handoff,
)


def counter_load(db: sqlite3.Connection, payload: dict, *, policy: str | None = None,
                 role: str | None = None) -> dict:
    request = object_fields(payload, "counter-load", "permit")
    permit = parse_permit(request["permit"], expected_role=role)

    existing = find_counter_load(db, permit["pair_no"], permit["counter"])
    if existing is not None:
        if existing != permit:
            raise BusinessError(409, "permit_conflict", pair_no=permit["pair_no"])
        # Re-delivering the original credential replays the same installed result.
        return {"pair_no": permit["pair_no"], "counter": permit["counter"]}

    insert_counter_load(db, permit)
    return {"pair_no": permit["pair_no"], "counter": permit["counter"]}


def counter_handoff(db: sqlite3.Connection, payload: dict, *, policy: str | None = None,
                    role: str | None = None) -> dict:
    request = object_fields(
        payload, "counter-handoff", "pair_no", "counter", "request_no", "outcome",
    )
    pair_no = identifier(request["pair_no"], "pair_no")
    counter = identifier(request["counter"], "counter")
    request_no = identifier(request["request_no"], "request_no")
    outcome = request["outcome"]
    if counter not in CABINETS:
        raise BusinessError(400, "invalid_counter", counter=counter)
    if outcome not in OUTCOMES:
        raise BusinessError(400, "invalid_outcome", outcome=outcome)
    if role is not None and counter != role:
        raise BusinessError(409, "wrong_counter", expected=role, counter=counter)

    permit = find_counter_load(db, pair_no, counter)
    if permit is None:
        raise BusinessError(404, "counter_pair_not_loaded", pair_no=pair_no, counter=counter)
    if permit["counter"] != counter:
        raise BusinessError(409, "wrong_counter", expected=permit["counter"], counter=counter)

    terminal = find_handoff(db, pair_no, counter)
    if terminal is not None:
        # Each cabinet/group has exactly one terminal; identical original numbers
        # with identical parameters replay the stored original receipt.
        if terminal.request_no == request_no and terminal.outcome == outcome:
            return terminal.receipt
        raise BusinessError(409, "counter_terminal_sealed", pair_no=pair_no, counter=counter)

    reused = find_handoff_by_request_no(db, request_no)
    if reused is not None and (reused.pair_no != pair_no or reused.counter != counter):
        raise BusinessError(409, "request_conflict", request_no=request_no)

    receipt = {
        "pair_no": pair_no,
        "counter": counter,
        "request_no": request_no,
        "revision": permit["revision"],
        "line_id": permit["line_id"],
        "occurrence": permit["occurrence"],
        "outcome": outcome,
    }
    handoff = CounterHandoff(
        pair_no=pair_no, counter=counter, request_no=request_no, outcome=outcome,
        occurrence=permit["occurrence"], receipt=receipt,
    )
    try:
        insert_handoff(db, handoff)
    except sqlite3.IntegrityError as error:
        raise BusinessError(409, "request_conflict", request_no=request_no) from error
    return receipt
