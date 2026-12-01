"""Persistence for dual-counter trial groups on the main and counter desks."""

from dataclasses import dataclass
import json
import sqlite3

EAST = "east"
WEST = "west"
CABINETS = (EAST, WEST)

DELIVERED = "delivered"
NOT_DELIVERED = "not_delivered"
OUTCOMES = (DELIVERED, NOT_DELIVERED)

POLICY_FIRST_CONFIRMED = "first_confirmed"
POLICY_EAST_AFTER_BOTH = "east_after_both"
POLICIES = (POLICY_FIRST_CONFIRMED, POLICY_EAST_AFTER_BOTH)
DEFAULT_POLICY = POLICY_FIRST_CONFIRMED

POLICY_ENV = "COUNTER_POLICY"
COUNTER_ROLE_ENV = "COUNTER_ROLE"


def initialize_counter_tables(db: sqlite3.Connection) -> None:
    # Main-desk records: one successfully formed group per frozen revision.
    db.execute('''
        CREATE TABLE IF NOT EXISTS counter_pairs (
            pair_no TEXT NOT NULL PRIMARY KEY,
            revision INTEGER NOT NULL REFERENCES revisions(revision),
            line_id TEXT NOT NULL,
            policy TEXT NOT NULL CHECK (policy IN ('first_confirmed', 'east_after_both')),
            east_occurrence TEXT NOT NULL,
            west_occurrence TEXT NOT NULL,
            permits_json TEXT NOT NULL,
            UNIQUE (revision),
            FOREIGN KEY (revision, line_id) REFERENCES script_lines(revision, line_id)
        )
    ''')
    # Reconciled counter originals on the main desk; one terminal per cabinet/group.
    db.execute('''
        CREATE TABLE IF NOT EXISTS counter_receipts (
            pair_no TEXT NOT NULL REFERENCES counter_pairs(pair_no),
            counter TEXT NOT NULL CHECK (counter IN ('east', 'west')),
            request_no TEXT NOT NULL,
            outcome TEXT NOT NULL CHECK (outcome IN ('delivered', 'not_delivered')),
            occurrence TEXT NOT NULL,
            receipt_json TEXT NOT NULL,
            first_status INTEGER NOT NULL,
            response_json TEXT NOT NULL,
            reconciled_order INTEGER NOT NULL,
            PRIMARY KEY (pair_no, counter)
        )
    ''')
    # Counter-desk records: permits carried away from the main desk. Each
    # cabinet keeps its own installed credential for a group.
    db.execute('''
        CREATE TABLE IF NOT EXISTS counter_loads (
            pair_no TEXT NOT NULL,
            counter TEXT NOT NULL CHECK (counter IN ('east', 'west')),
            permit_json TEXT NOT NULL,
            PRIMARY KEY (pair_no, counter)
        )
    ''')
    # Counter-desk terminal originals: exactly one terminal outcome per group/cabinet.
    db.execute('''
        CREATE TABLE IF NOT EXISTS counter_handoffs (
            pair_no TEXT NOT NULL,
            counter TEXT NOT NULL CHECK (counter IN ('east', 'west')),
            request_no TEXT NOT NULL UNIQUE,
            outcome TEXT NOT NULL CHECK (outcome IN ('delivered', 'not_delivered')),
            occurrence TEXT NOT NULL,
            receipt_json TEXT NOT NULL,
            PRIMARY KEY (pair_no, counter)
        )
    ''')


@dataclass(frozen=True)
class CounterPair:
    pair_no: str
    revision: int
    line_id: str
    policy: str
    east_occurrence: str
    west_occurrence: str
    permits: dict

    def occurrence_for(self, counter: str) -> str:
        if counter == EAST:
            return self.east_occurrence
        if counter == WEST:
            return self.west_occurrence
        raise KeyError(counter)


@dataclass(frozen=True)
class ReconciledReceipt:
    pair_no: str
    counter: str
    request_no: str
    outcome: str
    occurrence: str
    receipt: dict
    first_status: int
    response: dict
    reconciled_order: int


@dataclass(frozen=True)
class CounterHandoff:
    pair_no: str
    counter: str
    request_no: str
    outcome: str
    occurrence: str
    receipt: dict


def _pair_from_row(row: sqlite3.Row) -> CounterPair:
    return CounterPair(
        row["pair_no"], row["revision"], row["line_id"], row["policy"],
        row["east_occurrence"], row["west_occurrence"],
        json.loads(row["permits_json"]),
    )


def find_pair(db: sqlite3.Connection, pair_no: str) -> CounterPair | None:
    row = db.execute(
        "SELECT * FROM counter_pairs WHERE pair_no = ?", (pair_no,)
    ).fetchone()
    return None if row is None else _pair_from_row(row)


def find_pair_for_revision(db: sqlite3.Connection, revision: int) -> CounterPair | None:
    row = db.execute(
        "SELECT * FROM counter_pairs WHERE revision = ?", (revision,)
    ).fetchone()
    return None if row is None else _pair_from_row(row)


def insert_pair(db: sqlite3.Connection, pair: CounterPair) -> None:
    db.execute('''
        INSERT INTO counter_pairs (
            pair_no, revision, line_id, policy, east_occurrence, west_occurrence, permits_json
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
    ''', (
        pair.pair_no, pair.revision, pair.line_id, pair.policy,
        pair.east_occurrence, pair.west_occurrence,
        json.dumps(pair.permits, ensure_ascii=False),
    ))


def list_reconciled(db: sqlite3.Connection, pair_no: str) -> tuple[ReconciledReceipt, ...]:
    rows = db.execute('''
        SELECT * FROM counter_receipts WHERE pair_no = ? ORDER BY reconciled_order, rowid
    ''', (pair_no,)).fetchall()
    return tuple(
        ReconciledReceipt(
            row["pair_no"], row["counter"], row["request_no"], row["outcome"],
            row["occurrence"], json.loads(row["receipt_json"]),
            row["first_status"], json.loads(row["response_json"]),
            row["reconciled_order"],
        ) for row in rows
    )


def find_reconciled(db: sqlite3.Connection, pair_no: str, counter: str) -> ReconciledReceipt | None:
    row = db.execute('''
        SELECT * FROM counter_receipts WHERE pair_no = ? AND counter = ?
    ''', (pair_no, counter)).fetchone()
    if row is None:
        return None
    return ReconciledReceipt(
        row["pair_no"], row["counter"], row["request_no"], row["outcome"],
        row["occurrence"], json.loads(row["receipt_json"]),
        row["first_status"], json.loads(row["response_json"]),
        row["reconciled_order"],
    )


def next_reconciled_order(db: sqlite3.Connection, pair_no: str) -> int:
    row = db.execute(
        "SELECT COALESCE(MAX(reconciled_order), 0) + 1 AS next_order "
        "FROM counter_receipts WHERE pair_no = ?", (pair_no,)
    ).fetchone()
    return int(row["next_order"])


def insert_reconciled(db: sqlite3.Connection, record: ReconciledReceipt) -> None:
    db.execute('''
        INSERT INTO counter_receipts (
            pair_no, counter, request_no, outcome, occurrence, receipt_json,
            first_status, response_json, reconciled_order
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
    ''', (
        record.pair_no, record.counter, record.request_no, record.outcome,
        record.occurrence, json.dumps(record.receipt, ensure_ascii=False),
        record.first_status, json.dumps(record.response, ensure_ascii=False),
        record.reconciled_order,
    ))


def find_counter_load(db: sqlite3.Connection, pair_no: str, counter: str) -> dict | None:
    row = db.execute(
        "SELECT permit_json FROM counter_loads WHERE pair_no = ? AND counter = ?",
        (pair_no, counter),
    ).fetchone()
    return None if row is None else json.loads(row["permit_json"])


def insert_counter_load(db: sqlite3.Connection, permit: dict) -> None:
    db.execute('''
        INSERT INTO counter_loads (pair_no, counter, permit_json) VALUES (?, ?, ?)
    ''', (permit["pair_no"], permit["counter"], json.dumps(permit, ensure_ascii=False)))


def find_handoff(db: sqlite3.Connection, pair_no: str, counter: str) -> CounterHandoff | None:
    row = db.execute('''
        SELECT * FROM counter_handoffs WHERE pair_no = ? AND counter = ?
    ''', (pair_no, counter)).fetchone()
    if row is None:
        return None
    return CounterHandoff(
        row["pair_no"], row["counter"], row["request_no"], row["outcome"],
        row["occurrence"], json.loads(row["receipt_json"]),
    )


def find_handoff_by_request_no(db: sqlite3.Connection, request_no: str) -> CounterHandoff | None:
    row = db.execute(
        "SELECT * FROM counter_handoffs WHERE request_no = ?", (request_no,)
    ).fetchone()
    if row is None:
        return None
    return CounterHandoff(
        row["pair_no"], row["counter"], row["request_no"], row["outcome"],
        row["occurrence"], json.loads(row["receipt_json"]),
    )


def insert_handoff(db: sqlite3.Connection, handoff: CounterHandoff) -> None:
    db.execute('''
        INSERT INTO counter_handoffs (
            pair_no, counter, request_no, outcome, occurrence, receipt_json
        ) VALUES (?, ?, ?, ?, ?, ?)
    ''', (
        handoff.pair_no, handoff.counter, handoff.request_no, handoff.outcome,
        handoff.occurrence, json.dumps(handoff.receipt, ensure_ascii=False),
    ))
