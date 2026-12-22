from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session


def next_ref(db: Session, model, prefix: str, width: int = 4) -> str:
    """Next sequential reference such as ``PRB-0007`` for ``model.ref``."""
    refs = db.scalars(select(model.ref).where(model.ref.like(f"{prefix}-%")))
    numbers = [int(r[len(prefix) + 1 :]) for r in refs if r[len(prefix) + 1 :].isdigit()]
    return f"{prefix}-{(max(numbers) if numbers else 0) + 1:0{width}d}"
