"""新增告警归档快照表。"""

from alembic import op
import sqlalchemy as sa

revision = "005_alert_archives"
down_revision = "004_deleted_product_ids"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "alert_archives",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("alert_id", sa.String(160), nullable=False),
        sa.Column("type", sa.String(100), nullable=False),
        sa.Column("status", sa.String(40), nullable=False),
        sa.Column("product_id", sa.String(120), nullable=False),
        sa.Column("failure_count", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("operator_note", sa.Text(), nullable=True),
        sa.Column("metadata_json", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("archived_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("archive_reason", sa.String(120), nullable=False),
    )
    # 同一原告警 ID 可以跨多个周期形成独立快照。
    op.create_index("ix_alert_archives_alert_id", "alert_archives", ["alert_id"])
    op.create_index("ix_alert_archives_type", "alert_archives", ["type"])
    op.create_index("ix_alert_archives_status", "alert_archives", ["status"])
    op.create_index("ix_alert_archives_product_id", "alert_archives", ["product_id"])


def downgrade() -> None:
    op.drop_table("alert_archives")
