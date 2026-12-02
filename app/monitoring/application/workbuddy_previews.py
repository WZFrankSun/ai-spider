import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from time import monotonic
from uuid import uuid4


@dataclass(frozen=True)
class Preview:
    id: str
    owner: str
    kind: str
    details: dict
    expires_at: float


class PreviewNotFound(LookupError):
    pass


class PreviewStore:
    def __init__(self, *, now=monotonic, ttl_seconds=600):
        self._now = now
        self.ttl_seconds = ttl_seconds
        self._previews: dict[str, Preview] = {}
        self._results: dict[str, dict] = {}
        self._lock = asyncio.Lock()

    async def create(self, owner: str, kind: str, details: dict) -> Preview:
        async with self._lock:
            now = self._now()
            for id, preview in list(self._previews.items()):
                if preview.expires_at <= now:
                    del self._previews[id]
                    self._results.pop(id, None)
            if len(self._previews) >= 500:
                raise OverflowError("Too many pending previews")
            preview = Preview(uuid4().hex, owner, kind, details, now + self.ttl_seconds)
            self._previews[preview.id] = preview
            return preview

    async def confirm(self, id: str, owner: str, execute: Callable[[Preview], Awaitable[dict]]) -> dict:
        async with self._lock:
            preview = self._previews.get(id)
            if not preview or preview.owner != owner or preview.expires_at <= self._now():
                raise PreviewNotFound(id)
            if id not in self._results:
                self._results[id] = await execute(preview)
            return self._results[id]
