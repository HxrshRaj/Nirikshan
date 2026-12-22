from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from nirikshan import secdetect
from nirikshan.api.deps import get_db, rate_limit, require_role
from nirikshan.api.serializers import alert_out
from nirikshan.domain.enums import Role
from nirikshan.models import User
from nirikshan.schemas.alerting import AlertOut
from nirikshan.secdetect.service import ScanResult, scan_logs
from nirikshan.security import audit

router = APIRouter(tags=["security"], prefix="/security")
SAMPLE = Path(secdetect.__file__).parent / "samples" / "dev.log"


class LogScanIn(BaseModel):
    service: str = Field(min_length=1, max_length=120, pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
    environment: str = Field(default="production", min_length=1, max_length=60)
    content: str = Field(min_length=1, max_length=2_000_000, description="auth.log, combined web log or JSON-lines access log; may be mixed")


class LogScanOut(BaseModel):
    events: int
    skipped_lines: int
    already_open: int
    alerts: list[AlertOut]
    incidents: list[str]


def _out(r: ScanResult) -> LogScanOut:
    return LogScanOut(events=r.events, skipped_lines=r.skipped, already_open=r.repeated, alerts=[alert_out(a) for a in r.alerts],
                      incidents=[i.ref for i in r.incidents])


@router.post("/logs", response_model=LogScanOut, dependencies=[Depends(rate_limit("default"))])
def scan(payload: LogScanIn, db: Session = Depends(get_db), user: User = Depends(require_role(Role.ENGINEER))) -> LogScanOut:
    """Look for attacks in log text and open incidents for what is found."""
    r = scan_logs(db, payload.content, service=payload.service, environment=payload.environment)
    audit.record(db, actor=user.email, actor_role=user.role, action="security.scan_logs", resource_type="service", resource_id=payload.service,
                 note=f"{r.events} events, {len(r.alerts)} alerts")
    return _out(r)


@router.post("/sample", response_model=LogScanOut, dependencies=[Depends(rate_limit("default"))])
def sample(db: Session = Depends(get_db), user: User = Depends(require_role(Role.ADMIN))) -> LogScanOut:
    """Run the detections on the bundled synthetic log, so the incident pages have something to show."""
    r = scan_logs(db, SAMPLE.read_text("utf-8"), service="customer-portal", synthetic=True)
    audit.record(db, actor=user.email, actor_role=user.role, action="security.sample", resource_type="demo")
    return _out(r)
