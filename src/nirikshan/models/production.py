"""MES-style production support: problem management, known errors, on-call,
escalation and the factory escalation bridge.

These tables sit beside the incident aggregate rather than altering it: an
incident gets an optional ``IncidentProductionContext`` (line, tool, failure
signature, downtime) and may be linked to one ``Problem``.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import JSON, Boolean, Float, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from nirikshan.models.base import Base, Timestamps, UTCDateTime, UUIDPk


class IncidentProductionContext(UUIDPk, Base):
    """Factory context for an incident: which line/tool, what failed, how long production was down."""

    __tablename__ = "incident_production_context"
    __table_args__ = (
        UniqueConstraint("incident_id", name="uq_prodctx_incident"),
        Index("ix_prodctx_signature", "failure_signature"),
        Index("ix_prodctx_line_tool", "line", "tool"),
    )

    incident_id: Mapped[str] = mapped_column(ForeignKey("incidents.id", ondelete="CASCADE"), nullable=False)
    line: Mapped[str] = mapped_column(String(40), nullable=False)
    tool: Mapped[str] = mapped_column(String(40), nullable=False)
    failure_signature: Mapped[str] = mapped_column(String(120), nullable=False)
    production_impacting: Mapped[bool] = mapped_column(Boolean, default=False)
    downtime_minutes: Mapped[float] = mapped_column(Float, default=0.0)
    simulated: Mapped[bool] = mapped_column(Boolean, default=True)


class Problem(UUIDPk, Timestamps, Base):
    __tablename__ = "problems"
    __table_args__ = (Index("ix_problem_status", "status"), Index("ix_problem_signature", "failure_signature"))

    ref: Mapped[str] = mapped_column(String(20), unique=True, nullable=False)
    title: Mapped[str] = mapped_column(String(240), nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    failure_signature: Mapped[str] = mapped_column(String(120), default="")
    line: Mapped[str] = mapped_column(String(40), default="")
    tool: Mapped[str] = mapped_column(String(40), default="")
    owner: Mapped[str | None] = mapped_column(String(120))
    created_by: Mapped[str] = mapped_column(String(120), default="system")

    rca_status: Mapped[str] = mapped_column(String(16), default="NONE")  # NONE|DRAFT|APPROVED|REJECTED
    rca: Mapped[dict] = mapped_column(JSON, default=dict)  # {problem_statement, five_whys[], fishbone{}, root_cause, ...}
    rca_drafted_by: Mapped[str | None] = mapped_column(String(120))
    rca_edited_by: Mapped[str | None] = mapped_column(String(120))
    rca_reviewed_by: Mapped[str | None] = mapped_column(String(120))
    rca_reviewed_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    rca_review_note: Mapped[str] = mapped_column(Text, default="")

    workaround: Mapped[str] = mapped_column(Text, default="")
    permanent_fix: Mapped[str] = mapped_column(Text, default="")
    resolved_at: Mapped[datetime | None] = mapped_column(UTCDateTime)

    links: Mapped[list[ProblemIncidentLink]] = relationship(
        back_populates="problem", cascade="all, delete-orphan", order_by="ProblemIncidentLink.linked_at"
    )


class ProblemIncidentLink(UUIDPk, Base):
    __tablename__ = "problem_incident_links"
    __table_args__ = (UniqueConstraint("incident_id", name="uq_problem_link_incident"),)

    problem_id: Mapped[str] = mapped_column(ForeignKey("problems.id", ondelete="CASCADE"), nullable=False)
    incident_id: Mapped[str] = mapped_column(ForeignKey("incidents.id", ondelete="CASCADE"), nullable=False)
    linked_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    linked_by: Mapped[str] = mapped_column(String(120), default="system")
    reason: Mapped[str] = mapped_column(Text, default="")

    problem: Mapped[Problem] = relationship(back_populates="links")


class KnownError(UUIDPk, Timestamps, Base):
    __tablename__ = "known_errors"
    __table_args__ = (Index("ix_known_error_signature", "failure_signature"),)

    ref: Mapped[str] = mapped_column(String(20), unique=True, nullable=False)
    problem_id: Mapped[str] = mapped_column(ForeignKey("problems.id", ondelete="CASCADE"), nullable=False)
    title: Mapped[str] = mapped_column(String(240), nullable=False)
    failure_signature: Mapped[str] = mapped_column(String(120), nullable=False)
    symptom: Mapped[str] = mapped_column(Text, default="")
    root_cause: Mapped[str] = mapped_column(Text, default="")
    workaround: Mapped[str] = mapped_column(Text, nullable=False)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_by: Mapped[str] = mapped_column(String(120), default="system")


class OnCallRotation(UUIDPk, Timestamps, Base):
    """A 24x7 rotation: fixed-length shifts handed through ``members`` in order."""

    __tablename__ = "oncall_rotations"

    name: Mapped[str] = mapped_column(String(80), unique=True, nullable=False)
    members: Mapped[list] = mapped_column(JSON, nullable=False)  # ordered list of {email, name}
    shift_hours: Mapped[int] = mapped_column(Integer, default=12)
    anchor_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    manager: Mapped[str] = mapped_column(String(120), default="")


class EscalationPolicy(UUIDPk, Timestamps, Base):
    __tablename__ = "escalation_policies"

    severity: Mapped[str] = mapped_column(String(10), unique=True, nullable=False)
    steps: Mapped[list] = mapped_column(JSON, nullable=False)  # [{after_minutes, target}]
    open_bridge_when_production_down: Mapped[bool] = mapped_column(Boolean, default=False)
    ack_target_minutes: Mapped[int] = mapped_column(Integer, default=15)


class IncidentEscalation(UUIDPk, Base):
    __tablename__ = "incident_escalations"
    __table_args__ = (UniqueConstraint("incident_id", "level", name="uq_escalation_incident_level"),)

    incident_id: Mapped[str] = mapped_column(ForeignKey("incidents.id", ondelete="CASCADE"), nullable=False)
    level: Mapped[int] = mapped_column(Integer, nullable=False)
    target_role: Mapped[str] = mapped_column(String(24), nullable=False)  # primary|secondary|manager|bridge
    target: Mapped[str] = mapped_column(String(120), nullable=False)
    due_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    fired_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    channel: Mapped[str] = mapped_column(String(24), default="record-only")


class FactoryBridge(UUIDPk, Timestamps, Base):
    __tablename__ = "factory_bridges"
    __table_args__ = (Index("ix_bridge_status", "status"),)

    ref: Mapped[str] = mapped_column(String(20), unique=True, nullable=False)
    incident_id: Mapped[str] = mapped_column(ForeignKey("incidents.id", ondelete="CASCADE"), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)  # OPEN|MONITORING|CLOSED
    owner: Mapped[str] = mapped_column(String(120), nullable=False)
    line: Mapped[str] = mapped_column(String(40), default="")
    tool: Mapped[str] = mapped_column(String(40), default="")
    opened_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    downtime_started_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    closed_at: Mapped[datetime | None] = mapped_column(UTCDateTime)

    updates: Mapped[list[BridgeUpdate]] = relationship(
        back_populates="bridge", cascade="all, delete-orphan", order_by="BridgeUpdate.at"
    )


class BridgeUpdate(UUIDPk, Base):
    __tablename__ = "bridge_updates"

    bridge_id: Mapped[str] = mapped_column(ForeignKey("factory_bridges.id", ondelete="CASCADE"), nullable=False)
    at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    author: Mapped[str] = mapped_column(String(120), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)

    bridge: Mapped[FactoryBridge] = relationship(back_populates="updates")
