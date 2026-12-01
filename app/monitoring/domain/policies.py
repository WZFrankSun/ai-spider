from datetime import datetime, timedelta, timezone

from app.monitoring.config.platform_capabilities import PLATFORM_CAPABILITIES
from .models import Alert, AlertStatus, AlertType, ProductScanStatus, ScanObservation


ARCHIVABLE_ALERT_STATUSES = frozenset({AlertStatus.RESOLVED, AlertStatus.DISMISSED})


def is_archivable(alert: Alert, *, now: datetime, retention_hours: int) -> bool:
    if retention_hours < 1:
        raise ValueError("retention_hours must be at least 1")
    reference = alert.updated_at or alert.created_at
    if alert.status not in ARCHIVABLE_ALERT_STATUSES or reference is None:
        return False
    # 数据库读回的无时区时间戳按 UTC 解释，避免与带时区的截止时间比较失败。
    if reference.tzinfo is None:
        reference = reference.replace(tzinfo=timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    return reference < now - timedelta(hours=retention_hours)


def can_resolve_alert(alert: Alert, observation: ScanObservation) -> bool:
    return (
        alert.type == AlertType.PRODUCT_ADD_TO_CART_MISSING
        and alert.status == AlertStatus.PENDING_VERIFICATION
        and observation.status == ProductScanStatus.HEALTHY
        and bool(observation.matched_phrase)
    )


def supports_live_scan(product) -> bool:
    capability = PLATFORM_CAPABILITIES.get(product.platform)
    return bool(capability and capability.scannable and product.country in capability.countries)
