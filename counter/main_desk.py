"""Main-desk counter-pair opening, out-of-order reconciliation and status."""

from dataclasses import asdict
import sqlite3

from admission.eligibility import find_fulfillable_assignment
from admission.queries import pending_commitments
from contracts import BusinessError, HttpResult, identifier, object_fields, positive_integer
from counter.credentials import build_permit, resolve_policy, validate_original_receipt
from counter.tables import (
    CABINETS, DELIVERED, NOT_DELIVERED, EAST, WEST,
    CounterPair, ReconciledReceipt,
    find_pair, find_pair_for_revision, find_reconciled,
    insert_pair, insert_reconciled, list_reconciled, next_reconciled_order,
)
from draft.lines import require_line
from draft.revisions import require_frozen_revision
from issue.claims import FormalClaim, claimed_occurrences, insert_formal_claim, issued_line_ids
from issue.receipts import (
    FirstReceipt, find_receipt_by_number, find_receipt_for_line, insert_first_receipt,
)
from review.coverage import occurrences_covering_line
from review.observations import require_observation


def _status_payload(
    pair: CounterPair,
    receipts_by_counter: dict[str, dict],
    formal: FirstReceipt | None,
) -> dict:
    return {
        "pair_no": pair.pair_no,
        "revision": pair.revision,
        "line_id": pair.line_id,
        "policy": pair.policy,
        "receipts": {
            counter: receipts_by_counter[counter]
            for counter in CABINETS
            if counter in receipts_by_counter
        },
        "pending": [counter for counter in CABINETS if counter not in receipts_by_counter],
        "formal": asdict(formal) if formal is not None else None,
    }


def _winner_counter(pair: CounterPair, records: dict[str, ReconciledReceipt]) -> str | None:
    """Select the cabinet whose real delivery becomes the single formal source."""
    if pair.policy == "first_confirmed":
        # The first verified delivery in reconciliation order decides.
        ordered = sorted(records.values(), key=lambda record: record.reconciled_order)
        for record in ordered:
            if record.outcome == DELIVERED:
                return record.counter
        return None

    # east_after_both: both terminal outcomes must be in hand.
    if not all(counter in records for counter in CABINETS):
        return None
    east = records[EAST]
    west = records[WEST]
    if east.outcome == DELIVERED:
        return EAST  # East priority when both deliver; sole delivery otherwise.
    if west.outcome == DELIVERED:
        return WEST
    return None  # Both sealed as not-delivered: no adoption.


def _both_not_delivered(records: dict[str, ReconciledReceipt]) -> bool:
    return (
        all(counter in records for counter in CABINETS)
        and all(record.outcome == NOT_DELIVERED for record in records.values())
    )


def open_counter_pair(db: sqlite3.Connection, payload: dict, *, policy: str | None = None,
                      role: str | None = None) -> dict:
    request = object_fields(
        payload, "counter-pair", "revision", "line_id", "pair_no", "east", "west",
    )
    revision = positive_integer(request["revision"], "revision")
    line_id = identifier(request["line_id"], "line_id")
    pair_no = identifier(request["pair_no"], "pair_no")
    east_occurrence = identifier(request["east"], "east")
    west_occurrence = identifier(request["west"], "west")
    fixed_policy = resolve_policy(policy)

    # Original number takes priority: same parameters replay the same permits.
    previous = find_pair(db, pair_no)
    if previous is not None:
        same_parameters = (
            previous.revision == revision
            and previous.line_id == line_id
            and previous.east_occurrence == east_occurrence
            and previous.west_occurrence == west_occurrence
        )
        if not same_parameters:
            raise BusinessError(409, "pair_conflict", pair_no=pair_no)
        return {"pair_no": pair_no, "permits": previous.permits}

    require_frozen_revision(db, revision)
    require_line(db, revision, line_id)

    if find_pair_for_revision(db, revision) is not None:
        raise BusinessError(409, "counter_pair_exists", revision=revision)
    if line_id in issued_line_ids(db, revision):
        raise BusinessError(409, "already_issued", revision=revision, line_id=line_id)
    if next(
        (commitment for commitment in pending_commitments(db, revision)
         if commitment.line_id == line_id),
        None,
    ) is None:
        raise BusinessError(409, "not_admitted", revision=revision, line_id=line_id)

    east_observation = require_observation(db, revision, east_occurrence)
    west_observation = require_observation(db, revision, west_occurrence)
    covered = occurrences_covering_line(db, revision, line_id)
    east_covered = east_occurrence in covered
    west_covered = west_occurrence in covered
    if not east_covered or not west_covered:
        raise BusinessError(
            400, "coverage_mismatch", revision=revision, line_id=line_id,
            east=east_occurrence if not east_covered else None,
            west=west_occurrence if not west_covered else None,
        )
    if east_occurrence == west_occurrence:
        raise BusinessError(409, "duplicate_occurrence", east=east_occurrence, west=west_occurrence)

    formal_occurrences = claimed_occurrences(db, revision)
    for cabinet, occurrence in ((EAST, east_occurrence), (WEST, west_occurrence)):
        if occurrence in formal_occurrences:
            raise BusinessError(
                409, "occurrence_already_formal", counter=cabinet, occurrence=occurrence,
            )

    # Opening must preserve an independent basis for every other admitted line.
    other_lines = [
        commitment.line_id
        for commitment in pending_commitments(db, revision)
        if commitment.line_id != line_id
    ]
    if find_fulfillable_assignment(
        db, revision, other_lines, extra_excluded={east_occurrence, west_occurrence},
    ) is None:
        raise BusinessError(409, "no_independent_basis", revision=revision, line_id=line_id)

    permits = {
        EAST: build_permit(pair_no, EAST, revision, line_id, east_observation),
        WEST: build_permit(pair_no, WEST, revision, line_id, west_observation),
    }
    pair = CounterPair(
        pair_no=pair_no, revision=revision, line_id=line_id, policy=fixed_policy,
        east_occurrence=east_occurrence, west_occurrence=west_occurrence, permits=permits,
    )
    insert_pair(db, pair)
    return {"pair_no": pair_no, "permits": permits}


def counter_status(db: sqlite3.Connection, payload: dict, *, policy: str | None = None,
                   role: str | None = None) -> dict:
    request = object_fields(payload, "counter-status", "pair_no")
    pair_no = identifier(request["pair_no"], "pair_no")
    pair = find_pair(db, pair_no)
    if pair is None:
        raise BusinessError(404, "counter_pair_not_found", pair_no=pair_no)
    records = list_reconciled(db, pair_no)
    receipts_by_counter = {record.counter: record.receipt for record in records}
    formal = find_receipt_for_line(db, pair.revision, pair.line_id)
    return _status_payload(pair, receipts_by_counter, formal)


def reconcile_counter(db: sqlite3.Connection, payload: dict, *, policy: str | None = None,
                      role: str | None = None) -> HttpResult:
    request = object_fields(payload, "counter-reconcile", "pair_no", "receipt")
    pair_no = identifier(request["pair_no"], "pair_no")
    receipt = validate_original_receipt(request["receipt"])

    pair = find_pair(db, pair_no)
    if pair is None:
        raise BusinessError(404, "counter_pair_not_found", pair_no=pair_no)

    # A complete original must belong to this exact group and cabinet assignment.
    if receipt["pair_no"] != pair.pair_no:
        raise BusinessError(409, "counter_receipt_conflict", reason="pair_mismatch")
    if receipt["revision"] != pair.revision or receipt["line_id"] != pair.line_id:
        raise BusinessError(409, "counter_receipt_conflict", reason="group_mismatch")
    expected_occurrence = pair.occurrence_for(receipt["counter"])
    if receipt["occurrence"] != expected_occurrence:
        raise BusinessError(409, "counter_receipt_conflict", reason="occurrence_mismatch")

    # Re-delivery of the same original replays its first status code and response.
    prior = find_reconciled(db, pair_no, receipt["counter"])
    if prior is not None:
        if prior.request_no != receipt["request_no"] or prior.receipt != receipt:
            raise BusinessError(409, "counter_receipt_conflict", pair_no=pair_no,
                                counter=receipt["counter"])
        return HttpResult(prior.first_status, prior.response)

    records = {record.counter: record for record in list_reconciled(db, pair_no)}
    incoming = ReconciledReceipt(
        pair_no=pair_no, counter=receipt["counter"], request_no=receipt["request_no"],
        outcome=receipt["outcome"], occurrence=receipt["occurrence"], receipt=receipt,
        first_status=202, response={}, reconciled_order=next_reconciled_order(db, pair_no),
    )
    records[receipt["counter"]] = incoming

    formal = find_receipt_for_line(db, pair.revision, pair.line_id)
    if formal is None:
        winner_counter = _winner_counter(pair, records)
        if winner_counter is not None:
            winner = records[winner_counter]
            observation = require_observation(db, pair.revision, winner.occurrence)
            existing_request = find_receipt_by_number(db, winner.request_no)
            if existing_request is not None:
                if (existing_request.revision, existing_request.line_id) != (
                    pair.revision, pair.line_id,
                ):
                    raise BusinessError(
                        409, "request_conflict", request_no=winner.request_no,
                    )
                formal = existing_request
            else:
                claim = FormalClaim(pair.revision, pair.line_id, observation.occurrence)
                insert_formal_claim(db, claim)
                formal = insert_first_receipt(
                    db, winner.request_no, claim, observation,
                )

    resolved = formal is not None or _both_not_delivered(records)
    status_code = 200 if resolved else 202
    receipts_by_counter = {counter: record.receipt for counter, record in records.items()}
    response = _status_payload(pair, receipts_by_counter, formal)

    stored = ReconciledReceipt(
        pair_no=pair_no, counter=incoming.counter, request_no=incoming.request_no,
        outcome=incoming.outcome, occurrence=incoming.occurrence, receipt=receipt,
        first_status=status_code, response=response,
        reconciled_order=incoming.reconciled_order,
    )
    insert_reconciled(db, stored)
    return HttpResult(status_code, response)
