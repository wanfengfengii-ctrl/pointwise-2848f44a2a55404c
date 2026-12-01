"""How an open pair group constrains the ordinary admission/issue flow.

While a group is undecided its two assigned occurrences are still possible
adoption candidates and must not be used for other lines' formal signing.
Occurrences that have lost every chance of adoption (a cabinet sealed
not-delivered, or the priority east delivery already fixed under
east_after_both) are returned to ordinary use immediately.
"""

import sqlite3

from counter.tables import (
    NOT_DELIVERED, EAST,
    CounterPair, find_pair_for_revision, list_reconciled,
)
from issue.claims import issued_line_ids


def pair_state(db: sqlite3.Connection, revision: int) -> CounterPair | None:
    return find_pair_for_revision(db, revision)


def group_is_concluded(db: sqlite3.Connection, pair: CounterPair) -> bool:
    """A group is concluded once its line has a formal receipt, or both
    cabinets have reconciled a not-delivered terminal."""
    if pair.line_id in issued_line_ids(db, pair.revision):
        return True
    receipts = list_reconciled(db, pair.pair_no)
    if len(receipts) == 2 and all(r.outcome == NOT_DELIVERED for r in receipts):
        return True
    return False


def grouped_line_ids(db: sqlite3.Connection, revision: int) -> frozenset[str]:
    """Lines that may not be ordinarily first-signed while their group pending."""
    pair = find_pair_for_revision(db, revision)
    if pair is None or group_is_concluded(db, pair):
        return frozenset()
    return frozenset({pair.line_id})


def reserved_occurrences(db: sqlite3.Connection, revision: int) -> frozenset[str]:
    """Occurrences withheld from ordinary independent assignment."""
    pair = find_pair_for_revision(db, revision)
    if pair is None or group_is_concluded(db, pair):
        return frozenset()

    held = {pair.east_occurrence, pair.west_occurrence}
    for record in list_reconciled(db, pair.pair_no):
        own = pair.occurrence_for(record.counter)
        if pair.policy == "first_confirmed":
            # A reconciled delivery would already have adopted and concluded.
            # A not-delivered cabinet releases its own occurrence at once.
            if record.outcome == NOT_DELIVERED:
                held.discard(own)
        else:  # east_after_both: decision waits for both terminals.
            if record.counter == EAST:
                if record.outcome == NOT_DELIVERED:
                    held.discard(pair.east_occurrence)
                else:
                    # East delivered is verified: in a double delivery east
                    # wins, and if west fails east is the only delivery.
                    # The west occurrence can never be the formal source.
                    held.discard(pair.west_occurrence)
            elif record.outcome == NOT_DELIVERED:
                # West sealed not-delivered; only east can still be adopted.
                held.discard(pair.west_occurrence)
            # West delivered while east is unknown: both sides remain possible.
    return frozenset(held)
