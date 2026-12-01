from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone

from app.monitoring.application.alert_transitions import record_alert_transition
from app.monitoring.application.ports import AlertRepository
from app.monitoring.domain.models import AlertStatus


@dataclass(frozen=True)
class DismissRequest:
    operator: str
    reason: str
    note: str


class DismissAlert:
    def __init__(self, alerts: AlertRepository):
        self.alerts = alerts

    async def execute(self, alert_id: str, request: DismissRequest):
        alert = await self.alerts.get(alert_id)
        if alert is None:
            raise KeyError(f"unknown alert: {alert_id}")
        if alert.status == AlertStatus.DISMISSED:
            return alert
        if alert.status == AlertStatus.RESOLVED:
            raise ValueError("resolved alert cannot be dismissed")
        previous = alert.status
        alert.status = AlertStatus.DISMISSED
        closed_at = datetime.now(timezone.utc).isoformat()
        alert.metadata.update({
            "resolution_reason": request.reason,
            "resolution_note": request.note,
            "resolved_by": request.operator,
            "resolved_at": closed_at,
            "closed_at": closed_at,
        })
        await self.alerts.save(alert)
        await record_alert_transition(
            self.alerts, alert,
            previous=previous,
            reason=f"{request.reason}: {request.note}".strip(": "),
            operator=request.operator,
        )
        return alert
