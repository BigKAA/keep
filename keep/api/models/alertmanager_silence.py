from datetime import datetime, timezone
from enum import Enum

from pydantic import BaseModel, Field, validator


class AlertmanagerSilenceState(str, Enum):
    CREATING = "creating"
    ACTIVE = "active"
    DELETE_PENDING = "delete_pending"
    EXPIRED = "expired"
    DELETED = "deleted"


class AlertmanagerSilenceCreate(BaseModel):
    ends_at: datetime = Field(alias="endsAt")
    comment: str

    @validator("ends_at")
    def validate_ends_at(cls, value):
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("endsAt must be timezone-aware")
        if value <= datetime.now(timezone.utc):
            raise ValueError("endsAt must be in the future")
        return value

    @validator("comment")
    def validate_comment(cls, value):
        if not value.strip():
            raise ValueError("comment must not be empty")
        return value

    class Config:
        allow_population_by_field_name = True
