import logging

from app.monitoring.application.ports import AlertRepository
from app.monitoring.domain.models import Alert, AlertStatus


logger = logging.getLogger(__name__)


async def record_alert_transition(
    alerts: AlertRepository, alert: Alert, *, previous: AlertStatus | None,
    reason: str, operator: str, scan_id: str | None = None,
) -> None:
    if previous == alert.status:
        return
    # 状态已经保存，审计流水写入失败时不应让用户误以为状态更新失败。
    try:
        await alerts.record_transition(
            alert, from_status=previous.value if previous is not None else None,
            reason=reason, operator=operator, scan_id=scan_id,
        )
    except Exception:
        logger.exception("alert transition write failed: %s", alert.id)
