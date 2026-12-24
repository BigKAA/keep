from datetime import datetime
from uuid import UUID, uuid4

from sqlmodel import JSON, TEXT, Column, Field, Index, SQLModel, UniqueConstraint

from keep.api.models.alertmanager_silence import AlertmanagerSilenceState
from keep.api.models.db.helpers import DATETIME_COLUMN_TYPE


class AlertmanagerSilence(SQLModel, table=True):
    operation_id: UUID = Field(default_factory=uuid4, primary_key=True)
    tenant_id: str = Field(foreign_key="tenant.id", nullable=False, max_length=36)
    provider_id: str = Field(nullable=False, max_length=255)
    fingerprint: str = Field(nullable=False, max_length=255)
    source_fingerprint: str = Field(nullable=False, max_length=255)
    silence_id: str | None = Field(default=None, nullable=True, max_length=191)
    matchers: list[dict] = Field(
        default_factory=list, sa_column=Column(JSON, nullable=False)
    )
    starts_at: datetime = Field(sa_column=Column(DATETIME_COLUMN_TYPE, nullable=False))
    ends_at: datetime = Field(sa_column=Column(DATETIME_COLUMN_TYPE, nullable=False))
    origin: str = Field(nullable=False, max_length=32)
    state: str = Field(
        default=AlertmanagerSilenceState.CREATING.value,
        nullable=False,
        max_length=32,
    )
    delete_requested: bool = Field(default=False, nullable=False)
    local_sync_pending: bool = Field(default=False, nullable=False)
    created_by: str = Field(nullable=False)
    comment: str = Field(sa_column=Column(TEXT, nullable=False))
    created_at: datetime = Field(default_factory=datetime.utcnow, nullable=False)
    updated_at: datetime = Field(default_factory=datetime.utcnow, nullable=False)
    last_error: str | None = Field(default=None, sa_column=Column(TEXT, nullable=True))

    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "provider_id",
            "fingerprint",
            "silence_id",
            name="uq_alertmanager_silence_remote_identity",
        ),
        Index(
            "ix_alertmanager_silence_tenant_provider_fingerprint_state",
            "tenant_id",
            "provider_id",
            "fingerprint",
            "state",
        ),
        Index(
            "ix_alertmanager_silence_tenant_provider_silence",
            "tenant_id",
            "provider_id",
            "silence_id",
        ),
        Index(
            "ix_alertmanager_silence_state_ends_at",
            "state",
            "ends_at",
        ),
    )
