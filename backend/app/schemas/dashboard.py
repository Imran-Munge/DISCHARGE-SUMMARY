from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel


class DashboardStats(BaseModel):
    total_patients: int
    reports_generated: int
    saved_drafts: int
    reports_this_month: int


class TrendPoint(BaseModel):
    day: date
    count: int


class RecentPatient(BaseModel):
    id: str
    patient_code: str
    name: str
    updated_at: datetime
