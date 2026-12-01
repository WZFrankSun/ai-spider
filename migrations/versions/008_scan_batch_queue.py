"""保存等待批次及商品清单。"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.mysql import DATETIME

revision = "008_scan_batch_queue"
down_revision = "007_scan_batches"
branch_labels = None
depends_on = None


def upgrade() -> None:
    timestamp = sa.DateTime(timezone=True).with_variant(DATETIME(fsp=6), "mysql")
    op.add_column("scan_batches", sa.Column("queued_at", timestamp))
    op.add_column("scan_batches", sa.Column("requested_product_ids", sa.JSON()))


def downgrade() -> None:
    op.drop_column("scan_batches", "requested_product_ids")
    op.drop_column("scan_batches", "queued_at")
