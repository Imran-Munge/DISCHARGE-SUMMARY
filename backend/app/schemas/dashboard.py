from datetime import date, datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel


class DashboardStats(BaseModel):
    total_patients: int
    total_encounters: int
    reports_generated: int
    saved_drafts: int
    reports_this_month: int


class TrendPoint(BaseModel):
    day: date
    count: int


class CompletedSummaryItem(BaseModel):
    encounter_id: str
    draft_version_id: str
    encounter_number: str
    patient_code: str
    patient_name: str
    finalized_at: datetime


class CompletedSummariesResponse(BaseModel):
    items: list[CompletedSummaryItem]
    total: int
    page: int
    page_size: int


class RecentPatient(BaseModel):
    id: str
    patient_code: str
    name: str
    updated_at: datetime


class RecentEncounter(BaseModel):
    id: str
    encounter_number: str
    patient_id: str
    patient_code: str
    patient_name: str
    admission_date: datetime | None
    summary_status: Literal["draft", "in_review", "approved", "finalized"] | None
    encounter_status: Literal["draft", "in_progress", "completed", "cancelled"]
    updated_at: datetime
