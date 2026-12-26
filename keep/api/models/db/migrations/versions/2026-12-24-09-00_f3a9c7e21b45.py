"""Add Alertmanager silence persistence

Revision ID: f3a9c7e21b45
Revises: alert_audit_status_is_dedup
Create Date: 2026-12-24 09:00:00.000000

"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "f3a9c7e21b45"
down_revision = "alert_audit_status_is_dedup"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "alertmanagersilence",
        sa.Column("operation_id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.String(length=36), nullable=False),
        sa.Column("provider_id", sa.String(length=255), nullable=False),
        sa.Column("fingerprint", sa.String(length=255), nullable=False),
        sa.Column("source_fingerprint", sa.String(length=255), nullable=False),
        sa.Column("silence_id", sa.String(length=191), nullable=True),
        sa.Column("matchers", sa.JSON(), nullable=False),
        sa.Column("starts_at", sa.DateTime(), nullable=False),
        sa.Column("ends_at", sa.DateTime(), nullable=False),
        sa.Column("origin", sa.String(length=32), nullable=False),
        sa.Column("state", sa.String(length=32), nullable=False),
        sa.Column(
            "delete_requested", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
        sa.Column(
            "local_sync_pending",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
        sa.Column("created_by", sa.String(length=255), nullable=False),
        sa.Column("comment", sa.TEXT(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("last_error", sa.TEXT(), nullable=True),
        sa.UniqueConstraint(
            "tenant_id",
            "provider_id",
            "fingerprint",
            "silence_id",
            name="uq_alertmanager_silence_remote_identity",
        ),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenant.id"]),
        sa.PrimaryKeyConstraint("operation_id"),
    )
    op.create_index(
        "ix_alertmanager_silence_tenant_provider_fingerprint_state",
        "alertmanagersilence",
        ["tenant_id", "provider_id", "fingerprint", "state"],
        unique=False,
    )
    op.create_index(
        "ix_alertmanager_silence_tenant_provider_silence",
        "alertmanagersilence",
        ["tenant_id", "provider_id", "silence_id"],
        unique=False,
    )
    op.create_index(
        "ix_alertmanager_silence_state_ends_at",
        "alertmanagersilence",
        ["state", "ends_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        "ix_alertmanager_silence_state_ends_at", table_name="alertmanagersilence"
    )
    op.drop_index(
        "ix_alertmanager_silence_tenant_provider_silence",
        table_name="alertmanagersilence",
    )
    op.drop_index(
        "ix_alertmanager_silence_tenant_provider_fingerprint_state",
        table_name="alertmanagersilence",
    )
    op.drop_table("alertmanagersilence")
