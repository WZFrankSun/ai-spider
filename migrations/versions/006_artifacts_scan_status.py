"""为证据索引增加巡检结果。"""

from alembic import op
import sqlalchemy as sa

revision = "006_artifacts_scan_status"
down_revision = "005_alert_archives"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("artifacts", sa.Column("scan_status", sa.String(40), nullable=False, server_default=""))


def downgrade() -> None:
    op.drop_column("artifacts", "scan_status")
