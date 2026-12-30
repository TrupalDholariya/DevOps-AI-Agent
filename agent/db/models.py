from datetime import datetime
from typing import Annotated

from sqlalchemy import CheckConstraint, DateTime, FetchedValue, ForeignKey, Index, UniqueConstraint, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

PrimaryKey = Annotated[int, mapped_column(primary_key=True)]
Timestamp = Annotated[datetime, mapped_column(DateTime(timezone=True))]
Created = Annotated[datetime, mapped_column(DateTime(timezone=True), server_default=func.now())]


class Base(DeclarativeBase):
    pass


class Incident(Base):
    __tablename__ = "incidents"
    __table_args__ = (
        CheckConstraint("status IN ('open','resolved')"),
        Index("uq_open_incident_per_service", "service", unique=True,
              postgresql_where=text("status = 'open'")),
    )

    id: Mapped[PrimaryKey]
    service: Mapped[str]
    status: Mapped[str]
    severity: Mapped[str]
    opened_at: Mapped[Created]
    resolved_at: Mapped[Timestamp | None]


class Alert(Base):
    __tablename__ = "alerts"
    __table_args__ = (
        UniqueConstraint("fingerprint", "starts_at"),
        Index("ix_alerts_incident_status", "incident_id", "status"),
        CheckConstraint("status IN ('firing','resolved')"),
    )

    id: Mapped[PrimaryKey]
    incident_id: Mapped[int | None] = mapped_column(ForeignKey("incidents.id"))
    fingerprint: Mapped[str]
    starts_at: Mapped[Timestamp]
    ends_at: Mapped[Timestamp | None]
    status: Mapped[str]
    raw_payload: Mapped[dict] = mapped_column(JSONB)
    delivery_count: Mapped[int] = mapped_column(server_default="1")


class Job(Base):
    __tablename__ = "jobs"
    # Intake inserts jobs but cannot request the worker's review via RETURNING.
    __mapper_args__ = {"eager_defaults": False}
    __table_args__ = (
        CheckConstraint("status IN ('pending','cancelled','running','waiting_approval','awaiting_executor',"
                        "'completed','escalated')"),
        Index("ix_jobs_claim", "status", "lease_until", "id"),
    )

    id: Mapped[PrimaryKey]
    incident_id: Mapped[int] = mapped_column(ForeignKey("incidents.id"), unique=True)
    status: Mapped[str]
    attempts: Mapped[int] = mapped_column(server_default="0")
    revision: Mapped[int] = mapped_column(server_default="1")
    # Leave worker-owned fields out of restricted intake INSERT statements.
    proposal_version: Mapped[int | None] = mapped_column(server_default=FetchedValue())
    proposal_action: Mapped[str | None] = mapped_column(server_default=FetchedValue())
    diagnosis_review: Mapped[dict | None] = mapped_column(JSONB, deferred=True, server_default=FetchedValue())
    proposal_display: Mapped[dict | None] = mapped_column(JSONB, deferred=True, server_default=FetchedValue())
    proposal_expires_at: Mapped[Timestamp | None] = mapped_column(deferred=True, server_default=FetchedValue())
    steps: Mapped[int] = mapped_column(server_default="0")
    worker_id: Mapped[str | None] = mapped_column(server_default=FetchedValue())
    claim_token: Mapped[str | None] = mapped_column(server_default=FetchedValue())
    lease_until: Mapped[Timestamp | None] = mapped_column(server_default=FetchedValue())
    heartbeat_at: Mapped[Timestamp | None] = mapped_column(server_default=FetchedValue())
    completed_at: Mapped[Timestamp | None] = mapped_column(server_default=FetchedValue())
    last_error: Mapped[str | None] = mapped_column(server_default=FetchedValue())
    outcome: Mapped[str | None] = mapped_column(server_default=FetchedValue())
    executed_version: Mapped[int | None] = mapped_column(server_default=FetchedValue())
    created_at: Mapped[Created]


class Approval(Base):
    __tablename__ = "approvals"
    __table_args__ = (
        CheckConstraint("decision IN ('approve','reject')"),
        CheckConstraint("source IN ('page','api','cli')", name="approval_source"),
    )

    incident_id: Mapped[int] = mapped_column(ForeignKey("incidents.id"), primary_key=True)
    revision: Mapped[int] = mapped_column(primary_key=True)
    decision: Mapped[str]
    created_at: Mapped[Created]
    proposal_id: Mapped[str | None]
    actor: Mapped[str | None]
    source: Mapped[str | None]
    consumed_at: Mapped[Timestamp | None]


class AuditEvent(Base):
    __tablename__ = "audit_events"
    __table_args__ = (
        Index("uq_simulated_execution", "incident_id", unique=True,
              postgresql_where=text("event_type = 'simulated_execution'")),
    )
    # Intake can read the generated id only. Leave created_at on the server.
    __mapper_args__ = {"eager_defaults": False}

    id: Mapped[PrimaryKey]
    alert_id: Mapped[int] = mapped_column(ForeignKey("alerts.id"))
    incident_id: Mapped[int | None] = mapped_column(ForeignKey("incidents.id"))
    event_type: Mapped[str]
    details: Mapped[dict] = mapped_column(JSONB)
    created_at: Mapped[Created]
