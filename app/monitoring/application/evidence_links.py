from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path


def evidence_path(root: Path, raw: str | None) -> Path | None:
    if not raw:
        return None
    supplied_root = root
    root = root.resolve()
    value = Path(raw)
    if not value.is_absolute() and (Path.cwd().resolve() / value).is_relative_to(root):
        value = Path.cwd().resolve() / value
    if ".." in value.parts:
        return None
    try:
        if value.is_absolute():
            if value.is_relative_to(supplied_root):
                value = value.relative_to(supplied_root)
            elif not value.is_relative_to(root):
                # Windows 临时目录可能以 8.3 短名称写入数据库。
                parent = next((p for p in value.parents if "~" in str(p) and p.resolve() == root), None)
                if parent is None:
                    return None
                value = value.relative_to(parent)
        if value.anchor and not value.is_absolute():
            return None
        path = root / value
        if any(":" in part for part in path.relative_to(root).parts):
            return None
        resolved = path.resolve()
        if resolved != path or not resolved.is_relative_to(root) or resolved == root:
            return None
    except (OSError, RuntimeError, ValueError):
        return None
    return resolved


def match_scan_evidence(root, scans, records):
    """只认最终扫描记录的路径；重试中间图和多条记录共用的文件需单独核查。"""
    paths = defaultdict(list)
    for scan in scans:
        for kind in ("full", "roi"):
            path = evidence_path(root, getattr(scan.observation, f"{kind}_screenshot_path"))
            if path:
                paths[path].append((scan.product_id, scan.id, kind))
    by_path = defaultdict(list)
    for record in records:
        path = evidence_path(root, record.path)
        if path:
            by_path[path].append(record)
    links = {}
    for path, group in by_path.items():
        if len(group) == 1 and len(paths[path]) == 1:
            product_id, scan_id, kind = paths[path][0]
            record = group[0]
            if record.product_id == product_id and record.artifact_type == kind:
                links[record.artifact_id] = scan_id
    return links


def alert_evidence(alert, transitions, scans):
    """旧记录仅用有对应扫描的流水补充，不能从商品扫描时间猜测首次风险。"""
    metadata = dict(alert.metadata)
    alert_id = getattr(alert, "alert_id", alert.id)
    own_events = [event for event in transitions if event["alert_id"] == alert_id]
    openings = [event for event in own_events if event["from_status"] is None and event["to_status"] == "open"]
    if len(openings) == 1:
        scan = scans.get(openings[0]["scan_id"])
        if scan and scan.product_id == alert.product_id and scan.status.value == "inventory_risk":
            metadata.setdefault("first_risk_scan_id", scan.id)
            if alert.failure_count == 1:
                metadata.setdefault("latest_risk_scan_id", scan.id)
    if alert.status.value == "resolved":
        for event in reversed(own_events):
            if event["to_status"] == "resolved" and event["from_status"] != "resolved":
                scan = scans.get(event["scan_id"])
                if scan and scan.product_id == alert.product_id and scan.status.value == "healthy":
                    metadata.setdefault("recovery_scan_id", scan.id)
                break
    return metadata


def utc(value):
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def alert_closed_at(alert, metadata, transitions):
    if alert.status.value not in {"resolved", "dismissed"}:
        return None
    raw = metadata.get("closed_at")
    if raw:
        try:
            return utc(datetime.fromisoformat(raw))
        except (TypeError, ValueError):
            return None
    alert_id = getattr(alert, "alert_id", alert.id)
    dates = [utc(event["created_at"]) for event in transitions
             if event["alert_id"] == alert_id and event["to_status"] == alert.status.value
             and event["from_status"] != event["to_status"] and event.get("created_at")]
    if dates:
        return max(dates)
    return utc(alert.updated_at) if alert.updated_at else None


@dataclass
class AlertProtections:
    protected_scans: dict[str, set[str]] = field(default_factory=lambda: defaultdict(set))
    review_products: set[str] = field(default_factory=set)
    risk_ranges: list[tuple[str, str, str]] = field(default_factory=list)


def alert_protections(alerts, transitions, scans_by_id, now):
    result = AlertProtections()
    frequencies = Counter(getattr(alert, "alert_id", alert.id) for alert in alerts)
    by_alert = defaultdict(list)
    for event in transitions:
        by_alert[event["alert_id"]].append(event)
    for alert in alerts:
        if alert.type.value != "PRODUCT_ADD_TO_CART_MISSING":
            continue
        alert_id = getattr(alert, "alert_id", alert.id)
        events = by_alert[alert_id] if frequencies[alert_id] == 1 else []
        metadata = alert_evidence(alert, events, scans_by_id)
        closed = alert_closed_at(alert, metadata, events)
        expired = closed is not None and closed <= utc(now) - timedelta(days=7)
        keys = {"first_risk_scan_id": "inventory_risk", "latest_risk_scan_id": "inventory_risk"}
        if alert.status.value == "resolved":
            keys["recovery_scan_id"] = "healthy"
        valid = {}
        for key, status in keys.items():
            scan_id = metadata.get(key)
            scan = scans_by_id.get(scan_id) if isinstance(scan_id, str) else None
            if scan and scan.status.value == status and scan.product_id == alert.product_id:
                valid[key] = scan.id
                if not expired:
                    result.protected_scans[scan.id].add(key)
        first, last = valid.get("first_risk_scan_id"), valid.get("latest_risk_scan_id")
        if first and last and utc(scans_by_id[first].finished_at) <= utc(scans_by_id[last].finished_at):
            result.risk_ranges.append((alert.product_id, first, last))
        elif not expired:
            result.review_products.add(alert.product_id)
        if not expired and (len(valid) != len(keys) or (alert.status.value in {"resolved", "dismissed"} and not closed)):
            result.review_products.add(alert.product_id)
    return result
