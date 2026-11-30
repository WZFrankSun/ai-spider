import logging
from dataclasses import replace
from datetime import datetime

from app.monitoring.application.ports import ArtifactMetadata, ArtifactRecord, ArtifactRepository, ArtifactStore
from app.monitoring.domain.models import Product, ProductScanStatus


logger = logging.getLogger(__name__)


class ScanEvidence:
    def __init__(self, product: Product, store: ArtifactStore | None):
        self.product = product
        self.store = store
        self.records: list[ArtifactRecord] = []

    async def save(self, image: bytes, captured_at: datetime, kind: str) -> str:
        product = self.product
        metadata = ArtifactMetadata(product.country, product.platform, product.sku, kind, captured_at)
        ref = await self.store.save(image, metadata)
        self.records.append(ArtifactRecord(
            artifact_id=ref.artifact_id, product_id=product.id, country=metadata.country,
            platform=metadata.platform, sku=metadata.sku, artifact_type=kind,
            path=ref.artifact_id, created_at=captured_at,
        ))
        return ref.path

    async def index(self, repository: ArtifactRepository | None, status: ProductScanStatus) -> None:
        if repository is None or not self.records:
            return
        # 巡检结果要到截图之后才确定，同一轮证据用一次事务写入。
        try:
            await repository.add_many([replace(record, scan_status=status.value) for record in self.records])
        except Exception:
            # 截图已经落盘，索引故障不应改写既有业务判定。
            logger.exception("artifact indexing failed for product %s", self.product.id)
