"""保存扫描批次进度与逐商品结果。"""

from alembic import op
import sqlalchemy as sa

revision = "007_scan_batches"
down_revision = "006_artifacts_scan_status"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "scan_batches",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("status", sa.String(40), nullable=False),
        sa.Column("total", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("finished_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("healthy", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("inventory_risk", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("technical_failure", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("failed_product_ids", sa.JSON(), nullable=False),
        sa.Column("requested_by", sa.String(120), nullable=False, server_default=""),
        sa.Column("error_code", sa.String(120)),
        sa.Column("error_message", sa.Text()),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
    )
    op.create_index("ix_scan_batches_status", "scan_batches", ["status"])
    op.create_table(
        "scan_batch_items",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("batch_id", sa.String(64), sa.ForeignKey("scan_batches.id"), nullable=False),
        sa.Column("product_id", sa.String(120), nullable=False),
        sa.Column("status", sa.String(40), nullable=False),
        sa.Column("error_code", sa.String(120)),
        sa.Column("error_message", sa.Text()),
        sa.Column("scan_id", sa.String(160)),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("batch_id", "product_id", name="uq_scan_batch_items_batch_product"),
    )
    op.create_index("ix_scan_batch_items_batch_id", "scan_batch_items", ["batch_id"])
    op.create_index("ix_scan_batch_items_product_id", "scan_batch_items", ["product_id"])


def downgrade() -> None:
    op.drop_table("scan_batch_items")
    op.drop_table("scan_batches")
