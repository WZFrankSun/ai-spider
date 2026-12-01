from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from stat import S_ISREG

from PIL import Image

from app.monitoring.application.evidence_links import alert_protections, evidence_path, match_scan_evidence, utc


@dataclass(frozen=True)
class Decision:
    action: str
    reasons: tuple[str, ...]
    relative_path: str = ""
    size: int = 0


def usable_image(path):
    try:
        with Image.open(path, formats=["PNG"]) as image:
            image.verify()
    except (OSError, SyntaxError, ValueError, Image.DecompressionBombError):
        return False
    return True


def plan_retention(root: Path, records, scans, alerts, transitions, locked, now, retention_days):
    by_id = {scan.id: scan for scan in scans}
    links = match_scan_evidence(root, scans, records)
    protections = alert_protections(alerts, transitions, by_id, now)
    decisions = {}
    linked = defaultdict(list)
    paths = defaultdict(dict)
    file_info = {}
    for record in records:
        if record.deleted_at is not None:
            continue
        key = record.artifact_id
        if record.product_id not in locked:
            decisions[key] = Decision("protect", ("product_busy",))
            continue
        path = evidence_path(root, record.path)
        scan = by_id.get(links.get(key))
        if path is None or scan is None or record.scan_status != scan.status.value:
            decisions[key] = Decision("review", ("unsafe_or_unlinked",))
            continue
        try:
            info = path.stat()
        except FileNotFoundError:
            info = None
        except OSError:
            decisions[key] = Decision("review", ("file_unreadable",))
            continue
        if info and not S_ISREG(info.st_mode):
            decisions[key] = Decision("review", ("invalid_file",))
            continue
        size = info.st_size if info else 0
        file_info[key] = (path.relative_to(root).as_posix(), size)
        if size:
            paths[scan.id][record.artifact_type] = path
        linked[scan.id].append(record)

    by_product = defaultdict(list)
    for scan in scans:
        by_product[scan.product_id].append(scan)
    needs_validation = {max(history, key=lambda scan: (utc(scan.finished_at), scan.id)).id
                        for history in by_product.values()}
    needs_validation.update(last for _, _, last in protections.risk_ranges)
    complete = set()
    for scan in scans:
        if scan.id not in needs_validation and scan.status.value != "technical_failure":
            continue
        expected = {"full", "roi"}
        if scan.status.value == "technical_failure":
            expected = {kind for kind in expected if getattr(scan.observation, f"{kind}_screenshot_path")}
        if expected and expected <= paths[scan.id].keys() and all(usable_image(paths[scan.id][k]) for k in expected):
            complete.add(scan.id)

    ranges = defaultdict(list)
    for product, first, last in protections.risk_ranges:
        ranges[product].append((by_id[first], by_id[last]))

    for product, history in by_product.items():
        history.sort(key=lambda scan: (utc(scan.finished_at), scan.id))
        latest = history[-1]
        failures = [scan for scan in history if scan.status.value == "technical_failure" and scan.id in complete]
        latest_failure = failures[-1] if failures else None
        for scan in history:
            group = linked.get(scan.id)
            if not group:
                continue
            reasons = set(protections.protected_scans.get(scan.id, ()))
            status = scan.status.value
            action = "delete"
            if product in protections.review_products and status in {"healthy", "inventory_risk"}:
                action = "review"
                reasons.add("uncertain_alert")
            elif status == "healthy":
                if scan.id == latest.id or latest.id not in complete or utc(scan.finished_at) == utc(latest.finished_at):
                    reasons.add("latest_or_incomplete_replacement")
            elif status == "inventory_risk":
                belongs = False
                for first, last in ranges[product]:
                    if scan.id in {first.id, last.id} or utc(first.finished_at) < utc(scan.finished_at) < utc(last.finished_at):
                        belongs = True
                        if last.id in protections.protected_scans and last.id not in complete:
                            reasons.add("incomplete_risk_replacement")
                if not belongs and not reasons:
                    action = "review"
                    reasons.add("unknown_risk_episode")
            elif status == "technical_failure":
                captured = max(utc(record.created_at) for record in group)
                expired = captured <= utc(now) - timedelta(days=retention_days)
                if not expired and (latest_failure is None or utc(scan.finished_at) >= utc(latest_failure.finished_at)):
                    reasons.add("latest_failure")
            else:
                action = "review"
                reasons.add("unknown_status")
            if reasons and action == "delete":
                action = "protect"
            for record in group:
                decisions[record.artifact_id] = Decision(action, tuple(sorted(reasons)) or ("obsolete_evidence",),
                                                        *file_info[record.artifact_id])
    return decisions
