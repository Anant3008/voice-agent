from datetime import date, datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel


class Visit(BaseModel):
    id: int
    customer_id: int
    name: str
    appliance: str
    status: str
    suppressed: bool
    slot_id: int | None
    session: UUID | None
    details: dict
    service_date: date


class Slot(BaseModel):
    id: int
    name: str
    technician_id: int
    starts: datetime
    ends: datetime


class Waiting(BaseModel):
    visit_id: int
    queued_at: datetime
    preferred_hour: int | None
    status: str


class Escalation(BaseModel):
    id: int
    visit_id: int
    status: str
    urgent: bool
    reason: str
    resolution: str | None
    session: UUID | None


class Board(BaseModel):
    visits: list[Visit]
    slots: list[Slot]
    waitlist: list[Waiting]
    escalations: list[Escalation]


class SessionOpened(BaseModel):
    session: UUID


class Accepted(BaseModel):
    command: UUID


class Resolved(BaseModel):
    status: Literal["resolved"]
