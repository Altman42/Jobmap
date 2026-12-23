"""
Which hiring rows count as "hiring now".

A closed posting stays in the table: velocity and the company timeline are
computed from it. But the map, the headline count and the per-company count
all claim to show the present, and they used to include every posting ever
seen. A company that had taken down all its jobs still glowed green.

A posting can also go quiet without being closed: its board stopped answering
or the company was dropped from the list, so nobody can say whether it is
still open (see close_stale.py). After UNSEEN_DAYS such rows leave the live
view too, without a closing date being invented for them.

"Quiet" is measured from the newest observation in the database, not from the
clock. Otherwise an old local snapshot would show an empty map.
"""
from datetime import timedelta

from sqlalchemy import and_, func, or_

from .models import Event

UNSEEN_DAYS = 14


def is_live(db):
    """SQL condition: a layoff, or a posting that is still up."""
    newest = db.query(func.max(Event.last_seen_at)).filter(Event.kind == "hiring").scalar()
    still_up = [Event.closed_at.is_(None)]
    if newest is not None:
        still_up.append(or_(
            Event.last_seen_at.is_(None),
            Event.last_seen_at >= newest - timedelta(days=UNSEEN_DAYS),
        ))
    return or_(Event.kind != "hiring", and_(*still_up))
