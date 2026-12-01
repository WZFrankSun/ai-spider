from __future__ import annotations

from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.monitoring.adapters.mysql.models import ArtifactModel
from app.monitoring.adapters.mysql.evidence_queries import filename_filters
from app.monitoring.application.ports import ArtifactMetadata, ArtifactRecord, ArtifactRef


class SqlAlchemyArtifactRepository:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]):
        self.session_factory = session_factory

    async def add(
        self, product_id: str, metadata: ArtifactMetadata, ref: ArtifactRef, *, scan_status: str = "",
    ) -> None:
        await self.add_many([ArtifactRecord(
            artifact_id=ref.artifact_id, product_id=product_id, country=metadata.country,
            platform=metadata.platform, sku=metadata.sku, artifact_type=metadata.artifact_type,
            path=ref.path, created_at=metadata.captured_at, scan_status=scan_status,
        )])

    async def add_many(self, records: list[ArtifactRecord]) -> None:
        async with self.session_factory() as session, session.begin():
            for record in records:
                await session.merge(
                    ArtifactModel(
                        id=record.artifact_id, product_id=record.product_id, country=record.country,
                        platform=record.platform, sku=record.sku, artifact_type=record.artifact_type,
                        path=record.path, created_at=record.created_at, scan_status=record.scan_status,
                    )
                )

    async def list_for_product(self, product_id: str) -> list[ArtifactRecord]:
        return await self._list(ArtifactModel.product_id == product_id)

    async def get(self, artifact_id: str) -> ArtifactRecord | None:
        async with self.session_factory() as session:
            record = await session.get(ArtifactModel, artifact_id)
            return _to_record(record) if record is not None and record.id == artifact_id else None

    async def list_all(self) -> list[ArtifactRecord]:
        return await self._list()

    async def for_filenames(self, filenames: set[str]) -> list[ArtifactRecord]:
        records = []
        for criterion in filename_filters(ArtifactModel.path, filenames):
            records.extend(await self._list(criterion))
        return records

    async def list_active(self) -> list[ArtifactRecord]:
        return await self._list(ArtifactModel.deleted_at.is_(None))

    async def list_indexed_paths(self) -> set[str]:
        async with self.session_factory() as session:
            return set(await session.scalars(select(ArtifactModel.path)))

    async def list_healthy_before(self, product_id: str, *, before: datetime) -> list[ArtifactRecord]:
        return await self._list(
            ArtifactModel.deleted_at.is_(None), ArtifactModel.product_id == product_id,
            ArtifactModel.scan_status == "healthy", ArtifactModel.created_at < before,
        )

    async def list_by_scan_status(self, scan_status: str) -> list[ArtifactRecord]:
        return await self._list(ArtifactModel.scan_status == scan_status)

    async def _list(self, *criteria) -> list[ArtifactRecord]:
        async with self.session_factory() as session:
            result = await session.execute(
                select(ArtifactModel)
                .where(*criteria)
                .order_by(ArtifactModel.created_at, ArtifactModel.id)
            )
            return [_to_record(item) for item in result.scalars()]

    async def mark_deleted(self, artifact_id: str, deleted_at: datetime) -> None:
        async with self.session_factory() as session:
            async with session.begin():
                item = await session.get(ArtifactModel, artifact_id)
                if item is not None:
                    item.deleted_at = deleted_at


def _to_record(item: ArtifactModel) -> ArtifactRecord:
    return ArtifactRecord(
        artifact_id=item.id,
        product_id=item.product_id,
        country=item.country,
        platform=item.platform,
        sku=item.sku,
        artifact_type=item.artifact_type,
        path=item.path,
        created_at=item.created_at,
        deleted_at=item.deleted_at,
        scan_status=item.scan_status,
    )
