"""Defect triage items persisted by the Defect Triage Agent.

Revision ID: 20261224_0010
Revises: 20261223_0009
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "20261224_0010"
down_revision: str | None = "20261223_0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "defect_triage_items",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("triage_stable_id", sa.String(length=32), nullable=False),
        sa.Column("failure_analysis_run_id", sa.UUID(), nullable=False),
        sa.Column("failure_finding_id", sa.UUID(), nullable=False),
        sa.Column("workspace_id", sa.UUID(), nullable=False),
        sa.Column("project_id", sa.UUID(), nullable=False),
        sa.Column("execution_run_id", sa.UUID(), nullable=False),
        sa.Column("test_name", sa.String(length=512), nullable=False),
        sa.Column("failure_category", sa.String(length=32), nullable=False),
        sa.Column("severity", sa.String(length=32), nullable=False),
        sa.Column("priority", sa.String(length=32), nullable=False),
        sa.Column("suggested_owner", sa.String(length=64), nullable=False),
        sa.Column("duplicate_group_key", sa.String(length=32), nullable=True),
        sa.Column("cluster_size", sa.Integer(), server_default="1", nullable=False),
        sa.Column("cluster_summary", sa.Text(), nullable=False),
        sa.Column("ticket_title", sa.String(length=256), nullable=False),
        sa.Column("ticket_description", sa.Text(), nullable=False),
        sa.Column(
            "ticket_labels",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default="[]",
            nullable=False,
        ),
        sa.Column("requires_human_review", sa.Boolean(), server_default="true", nullable=False),
        sa.Column("review_status", sa.String(length=32), server_default="pending", nullable=False),
        sa.Column("review_reason", sa.Text(), nullable=False),
        sa.Column("confidence_score", sa.Float(), nullable=False),
        sa.Column(
            "metadata_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default="{}",
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["failure_analysis_run_id"], ["failure_analysis_runs.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["failure_finding_id"], ["failure_findings.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_defect_triage_items_run", "defect_triage_items", ["failure_analysis_run_id"]
    )
    op.create_index(
        "ix_defect_triage_items_finding", "defect_triage_items", ["failure_finding_id"]
    )
    op.create_index(
        "ix_defect_triage_items_project", "defect_triage_items", ["project_id"]
    )


def downgrade() -> None:
    op.drop_index("ix_defect_triage_items_project", table_name="defect_triage_items")
    op.drop_index("ix_defect_triage_items_finding", table_name="defect_triage_items")
    op.drop_index("ix_defect_triage_items_run", table_name="defect_triage_items")
    op.drop_table("defect_triage_items")