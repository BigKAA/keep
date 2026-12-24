"""Add Alertmanager silence persistence

Revision ID: f3a9c7e21b45
Revises: 67ff7efffed4
Create Date: 2026-12-24 09:00:00.000000

"""

import sqlalchemy as sa
import sqlmodel
from alembic import op

# revision identifiers, used by Alembic.
revision = "f3a9c7e21b45"
down_revision = "67ff7efffed4"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "alertmanagersilence",
        sa.Column("operation_id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("provider_id", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("fingerprint", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column(
            "source_fingerprint", sqlmodel.sql.sqltypes.AutoString(), nullable=False
        ),
        sa.Column("silence_id", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("matchers", sa.JSON(), nullable=False),
        sa.Column("starts_at", sa.DateTime(), nullable=False),
        sa.Column("ends_at", sa.DateTime(), nullable=False),
        sa.Column("origin", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("state", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column(
            "delete_requested", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
        sa.Column(
            "local_sync_pending",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
        sa.Column("created_by", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("comment", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("last_error", sa.TEXT(), nullable=True),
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
