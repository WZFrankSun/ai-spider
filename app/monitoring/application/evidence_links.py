from collections import defaultdict
from pathlib import Path


def evidence_path(root: Path, raw: str | None) -> Path | None:
    if not raw:
        return None
    supplied_root = root
    root = root.resolve()
    value = Path(raw)
    if ".." in value.parts:
        return None
    if value.is_absolute() and value.is_relative_to(supplied_root):
        value = value.relative_to(supplied_root)
    path = root / value
    try:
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
    for event in transitions:
        if event["alert_id"] != getattr(alert, "alert_id", alert.id):
            continue
        scan = scans.get(event["scan_id"])
        if scan is None or scan.product_id != alert.product_id:
            continue
        if event["from_status"] is None and event["to_status"] == "open" and scan.status.value == "inventory_risk":
            metadata.setdefault("first_risk_scan_id", scan.id)
            if alert.failure_count == 1:
                metadata.setdefault("latest_risk_scan_id", scan.id)
        if event["to_status"] == "resolved" and scan.status.value == "healthy" and alert.status.value == "resolved":
            metadata.setdefault("recovery_scan_id", scan.id)
            metadata.setdefault("closed_at", scan.finished_at.isoformat())
    return metadata
