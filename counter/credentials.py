"""Self-contained cabinet credentials and original-receipt codecs."""

import os

from contracts import BusinessError, identifier, positive_integer
from counter.tables import (
    CABINETS, DEFAULT_POLICY, OUTCOMES, POLICIES, POLICY_ENV,
)
from review.observations import Observation


PERMIT_FIELDS = (
    "pair_no", "counter", "revision", "line_id", "occurrence",
    "occurrence_order", "clip_id", "source",
)
RECEIPT_FIELDS = (
    "pair_no", "counter", "request_no", "revision", "line_id",
    "occurrence", "outcome",
)


def resolve_policy(explicit: str | None = None) -> str:
    policy = explicit if explicit is not None else os.environ.get(POLICY_ENV)
    if policy is None or policy == "":
        return DEFAULT_POLICY
    if policy not in POLICIES:
        raise BusinessError(400, "invalid_policy", policy=policy)
    return policy


def build_permit(
    pair_no: str, counter: str, revision: int, line_id: str, observation: Observation
) -> dict:
    if counter not in CABINETS:
        raise ValueError(f"Unknown cabinet: {counter!r}")
    return {
        "pair_no": pair_no,
        "counter": counter,
        "revision": revision,
        "line_id": line_id,
        "occurrence": observation.occurrence,
        "occurrence_order": observation.occurrence_order,
        "clip_id": observation.clip_id,
        "source": observation.source,
    }


def parse_permit(value, *, expected_role: str | None = None) -> dict:
    if not isinstance(value, dict) or set(value) != set(PERMIT_FIELDS):
        raise BusinessError(400, "invalid_permit", fields=list(PERMIT_FIELDS))
    pair_no = identifier(value["pair_no"], "permit.pair_no")
    counter = identifier(value["counter"], "permit.counter")
    if counter not in CABINETS:
        raise BusinessError(400, "invalid_counter", counter=counter)
    if expected_role is not None and counter != expected_role:
        raise BusinessError(409, "wrong_counter", expected=expected_role, counter=counter)
    revision = positive_integer(value["revision"], "permit.revision")
    line_id = identifier(value["line_id"], "permit.line_id")
    occurrence = identifier(value["occurrence"], "permit.occurrence")
    occurrence_order = positive_integer(value["occurrence_order"], "permit.occurrence_order")
    clip_id = identifier(value["clip_id"], "permit.clip_id")
    source = validate_source(value["source"])
    permit = {
        "pair_no": pair_no, "counter": counter, "revision": revision,
        "line_id": line_id, "occurrence": occurrence,
        "occurrence_order": occurrence_order, "clip_id": clip_id, "source": source,
    }
    return permit


def validate_source(value) -> str:
    # Source is the editor-supplied trace reference: non-empty printable <= 4000 chars.
    if not isinstance(value, str) or not value.strip() or len(value) > 4000:
        raise BusinessError(400, "invalid_input", field="permit.source")
    if value != value.strip() or not value.isprintable():
        raise BusinessError(400, "invalid_input", field="permit.source")
    return value


def validate_original_receipt(value) -> dict:
    """Validate the complete original receipt handed back to the main desk."""
    if not isinstance(value, dict) or set(value) != set(RECEIPT_FIELDS):
        raise BusinessError(400, "invalid_receipt", fields=list(RECEIPT_FIELDS))
    receipt = {
        "pair_no": identifier(value["pair_no"], "receipt.pair_no"),
        "counter": identifier(value["counter"], "receipt.counter"),
        "request_no": identifier(value["request_no"], "receipt.request_no"),
        "revision": positive_integer(value["revision"], "receipt.revision"),
        "line_id": identifier(value["line_id"], "receipt.line_id"),
        "occurrence": identifier(value["occurrence"], "receipt.occurrence"),
        "outcome": value["outcome"],
    }
    if receipt["counter"] not in CABINETS:
        raise BusinessError(400, "invalid_counter", counter=receipt["counter"])
    if receipt["outcome"] not in OUTCOMES:
        raise BusinessError(400, "invalid_outcome", outcome=receipt["outcome"])
    return receipt
