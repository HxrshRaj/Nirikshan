"""24x7 on-call: fixed-length shifts handed through an ordered member list.

Shift *k* starts at ``anchor_at + k * shift_hours``. The primary for shift *k*
is ``members[k % n]`` and the secondary is the next member, so every member
is primary once and secondary once per cycle and the two are never the same
person (for n >= 2).
"""

from __future__ import annotations

import itertools
import math
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from nirikshan.core.clock import utcnow
from nirikshan.core.errors import NotFoundError, ValidationFailure
from nirikshan.models import OnCallRotation

DEFAULT_ROTATION = "fab-production-support"


def create_rotation(
    db: Session, *, name: str, members: list[dict], shift_hours: int = 12, anchor_at: datetime, manager: str = ""
) -> OnCallRotation:
    if len(members) < 2:
        raise ValidationFailure("a 24x7 rotation needs at least 2 members (primary + secondary)")
    if shift_hours <= 0 or 24 % shift_hours != 0:
        raise ValidationFailure("shift_hours must divide 24 (e.g. 8, 12, 24)")
    emails = [m.get("email", "") for m in members]
    if any(not e for e in emails) or len(set(emails)) != len(emails):
        raise ValidationFailure("every member needs a unique email")
    rot = OnCallRotation(name=name, members=members, shift_hours=shift_hours, anchor_at=anchor_at, manager=manager)
    db.add(rot)
    db.flush()
    return rot


def get_rotation(db: Session, name: str = DEFAULT_ROTATION) -> OnCallRotation:
    rot = db.scalar(select(OnCallRotation).where(OnCallRotation.name == name))
    if rot is None:
        raise NotFoundError(f"on-call rotation {name} not found")
    return rot


def _anchor(rot: OnCallRotation) -> datetime:
    return rot.anchor_at


def shift_index(rot: OnCallRotation, at: datetime) -> int:
    return math.floor((at - _anchor(rot)).total_seconds() / (rot.shift_hours * 3600))


def shift(rot: OnCallRotation, index: int) -> dict:
    n = len(rot.members)
    start = _anchor(rot) + timedelta(hours=rot.shift_hours * index)
    return {
        "index": index,
        "start": start,
        "end": start + timedelta(hours=rot.shift_hours),
        "primary": rot.members[index % n],
        "secondary": rot.members[(index + 1) % n],
        "manager": rot.manager,
    }


def on_call_at(rot: OnCallRotation, at: datetime | None = None) -> dict:
    return shift(rot, shift_index(rot, at or utcnow()))


def schedule(rot: OnCallRotation, *, start: datetime | None = None, hours: int = 168) -> list[dict]:
    first = shift_index(rot, start or utcnow())
    count = max(1, math.ceil(hours / rot.shift_hours))
    return [shift(rot, first + i) for i in range(count)]


def coverage_gaps(rot: OnCallRotation, *, start: datetime, hours: int) -> list[tuple[datetime, datetime]]:
    """Gaps in a schedule window. Contiguous shifts by construction, so this is a check, expected empty."""
    shifts = schedule(rot, start=start, hours=hours)
    gaps = []
    for a, b in itertools.pairwise(shifts):
        if b["start"] > a["end"]:
            gaps.append((a["end"], b["start"]))
    return gaps
