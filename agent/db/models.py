from datetime import datetime
from typing import Annotated

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, UniqueConstraint, func, text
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
    __table_args__ = (CheckConstraint("status IN ('pending','cancelled')"),)

    id: Mapped[PrimaryKey]
    incident_id: Mapped[int] = mapped_column(ForeignKey("incidents.id"), unique=True)
    status: Mapped[str]
    attempts: Mapped[int] = mapped_column(server_default="0")
    created_at: Mapped[Created]


class AuditEvent(Base):
    __tablename__ = "audit_events"
    # Intake can read the generated id only. Leave created_at on the server.
    __mapper_args__ = {"eager_defaults": False}

    id: Mapped[PrimaryKey]
    alert_id: Mapped[int] = mapped_column(ForeignKey("alerts.id"))
    incident_id: Mapped[int | None] = mapped_column(ForeignKey("incidents.id"))
    event_type: Mapped[str]
    details: Mapped[dict] = mapped_column(JSONB)
    created_at: Mapped[Created]
