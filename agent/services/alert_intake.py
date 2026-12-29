from sqlalchemy import Engine, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from agent.db.models import Alert, AuditEvent, Incident, Job
from agent.schemas.alertmanager import Notification, NotificationAlert
from agent.services.service_mapping import affected_service


def store(engine: Engine, notification: Notification) -> None:
    with Session(engine) as session, session.begin():
        deliveries = [(affected_service(a.labels, a.fingerprint), a) for a in notification.alerts]
        # Lock all affected services in a consistent order before reading open incidents.
        for service in sorted({key for key, _ in deliveries}):
            session.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(service, 0))))
        # Attach new firing alerts before closing older ones in the same notification.
        for service, item in sorted(deliveries, key=lambda pair: (
            pair[1].status, pair[1].fingerprint, pair[1].startsAt
        )):
            record_delivery(session, item, service)


def record_delivery(session: Session, item: NotificationAlert, service: str) -> None:
    payload = item.model_dump(mode="json")
    resolved = item.status == "resolved"
    # PostgreSQL serializes conflicting deliveries until the winning transaction
    # commits. Only the first delivery can return a count of one.
    stmt = insert(Alert).values(
        fingerprint=item.fingerprint, starts_at=item.startsAt,
        status=item.status, ends_at=item.endsAt if resolved else None,
        raw_payload=payload,
    ).on_conflict_do_update(
        index_elements=[Alert.fingerprint, Alert.starts_at],
        set_={"delivery_count": Alert.delivery_count + 1},
    ).returning(Alert)
    alert = session.scalars(stmt, execution_options={"populate_existing": True}).one()
    event = "duplicate"
    if alert.delivery_count == 1 and not resolved:
        incident = session.scalar(select(Incident).filter_by(service=service, status="open"))
        if incident is None:
            incident = Incident(service=service, status="open",
                                severity=item.labels.get("severity", "unknown"))
            session.add(incident)
            session.flush()
            session.add(Job(incident_id=incident.id, status="pending"))
            event = "incident_opened"
        else:
            event = "alert_attached"
        alert.incident_id = incident.id
    elif alert.delivery_count == 1:
        # Keep the occurrence so a delayed firing cannot reopen it.
        event = "resolved_without_firing"
    elif resolved and alert.status == "firing":
        alert.status = "resolved"
        alert.ends_at = item.endsAt
        alert.raw_payload = payload
        session.flush()
        linked = Alert.incident_id == alert.incident_id
        event = "alert_resolved"
        if not session.scalar(select(Alert.id).where(linked, Alert.status == "firing").limit(1)):
            last_end = session.scalar(select(func.max(Alert.ends_at)).where(linked))
            session.execute(update(Incident).where(Incident.id == alert.incident_id)
                            .values(status="resolved", resolved_at=last_end))
            event = "incident_resolved"

    # Only a change to the investigation evidence invalidates a proposal.
    if event in {"alert_attached", "alert_resolved", "incident_resolved"}:
        session.execute(update(Job).where(Job.incident_id == alert.incident_id)
                        .values(revision=Job.revision + 1))

    session.add(AuditEvent(
        alert_id=alert.id, incident_id=alert.incident_id, event_type=event,
        details={"received": item.status, "delivery": alert.delivery_count},
    ))
