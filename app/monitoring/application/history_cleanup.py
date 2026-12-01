from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.monitoring.application.evidence_links import alert_closed_at, alert_protections, evidence_path, match_scan_evidence, utc


@dataclass
class HistorySnapshot:
    scans: list
    alerts: list
    archives: list
    transitions: list
    batches: list
    items: list
    artifacts: list


@dataclass
class HistoryPlan:
    ids: dict
    protected: dict
    review: dict

    @property
    def counts(self):
        return {name: len(ids) for name, ids in self.ids.items()}


@dataclass
class HistoryReport:
    candidate_counts: dict
    deleted_counts: dict
    protected: dict
    review: dict
    failed_count: int = 0


def plan_history(snapshot, *, now, root, busy):
    cutoff = utc(now) - timedelta(days=7)
    ids = {name: set() for name in (
        "alerts", "alert_archives", "alert_transitions", "scan_batches",
        "scan_batch_items", "scan_runs", "artifacts",
    )}
    protected, review = Counter(), Counter()
    alerts = snapshot.alerts + snapshot.archives
    frequency = Counter(getattr(alert, "alert_id", alert.id) for alert in alerts)
    transitions = defaultdict(list)
    for event in snapshot.transitions:
        transitions[event["alert_id"]].append(event)
    for table, rows in (("alerts", snapshot.alerts), ("alert_archives", snapshot.archives)):
        for alert in rows:
            alert_id = getattr(alert, "alert_id", alert.id)
            # 旧归档可能复用 ID，流水可能来自已经清掉的另一次归档。
            events = transitions[alert_id] if table == "alerts" and frequency[alert_id] == 1 else []
            closed = alert_closed_at(alert, alert.metadata, events)
            if closed and closed <= cutoff and not busy(alert.product_id):
                ids[table].add(alert.id)
            elif closed is None and alert.status.value in ("resolved", "dismissed"):
                review["terminal_time_unknown"] += 1
            else:
                protected["retained_alert"] += 1
    retained_alert_ids = {row.id for row in snapshot.alerts if row.id not in ids["alerts"]}
    retained_alert_ids.update(row.alert_id for row in snapshot.archives if row.id not in ids["alert_archives"])
    expired_alert_ids = {row.id for row in snapshot.alerts if row.id in ids["alerts"]}
    expired_alert_ids.update(row.alert_id for row in snapshot.archives if row.id in ids["alert_archives"])
    for key in expired_alert_ids - retained_alert_ids:
        ids["alert_transitions"].update(row["id"] for row in transitions[key])

    for batch in snapshot.batches:
        if batch.status in ("finished", "failed") and batch.finished_at and utc(batch.finished_at) <= cutoff:
            ids["scan_batches"].add(batch.id)
        else:
            protected["retained_batch"] += 1
    scan_protection = defaultdict(set)
    for batch_id, product_id, scan_id in snapshot.items:
        if batch_id in ids["scan_batches"]:
            ids["scan_batch_items"].add((batch_id, product_id))
        elif scan_id:
            scan_protection[scan_id].add("retained_batch_scan")

    scans = {scan.id: scan for scan in snapshot.scans}
    links = alert_protections(alerts, snapshot.transitions, scans, now)
    for key in links.protected_scans:
        scan_protection[key].add("alert_evidence")
    pending = [record for record in snapshot.artifacts if record.deleted_at is None]
    matches = match_scan_evidence(root, snapshot.scans, snapshot.artifacts)
    for record in pending:
        if scan_id := matches.get(record.artifact_id):
            scan_protection[scan_id].add("artifact_cleanup_pending")
    latest, reliable = {}, {}
    for scan in sorted(scans.values(), key=lambda row: (utc(row.finished_at), row.id)):
        latest[scan.product_id] = scan.id
        if scan.status.value in ("healthy", "inventory_risk"):
            reliable[scan.product_id] = scan.id
    for key in latest.values():
        scan_protection[key].add("latest_scan")
    for key in reliable.values():
        scan_protection[key].add("latest_reliable_scan")

    retained_paths = set()
    for key, scan in scans.items():
        reasons = scan_protection[key]
        if busy(scan.product_id):
            reasons.add("product_busy")
        if scan.product_id in links.review_products and scan.status.value in ("inventory_risk", "healthy"):
            reasons.add("uncertain_alert_evidence")
        if utc(scan.finished_at) <= cutoff and not reasons:
            ids["scan_runs"].add(key)
        else:
            protected.update(reasons or ("scan_within_retention",))
            for kind in ("full", "roi"):
                retained_paths.add(evidence_path(root, getattr(scan.observation, f"{kind}_screenshot_path")))

    for artifact in snapshot.artifacts:
        if not artifact.deleted_at or utc(artifact.deleted_at) > cutoff or busy(artifact.product_id):
            protected["retained_artifact_index"] += 1
            continue
        path = evidence_path(root, artifact.path)
        if path is None:
            review["unsafe_artifact_path"] += 1
        elif path in retained_paths:
            protected["referenced_artifact_index"] += 1
        else:
            try:
                path.lstat()
            except FileNotFoundError:
                ids["artifacts"].add(artifact.artifact_id)
            except OSError:
                review["unreadable_artifact_path"] += 1
            else:
                protected["artifact_file_present"] += 1
    return HistoryPlan(ids, dict(protected), dict(review))


class HistoryCleanup:
    def __init__(self, repository, root: Path, coordinator):
        self.repository = repository
        self.root = root
        self.coordinator = coordinator

    async def execute(self, *, dry_run=True, now=None):
        current = now or datetime.now(timezone.utc)

        def planner(snapshot):
            return plan_history(snapshot, now=current, root=self.root, busy=self.coordinator.is_active)

        return await self.repository.cleanup_history(planner, dry_run=dry_run)
