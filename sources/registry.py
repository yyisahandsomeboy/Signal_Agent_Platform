"""Source Registry unifying offline disk captures and live receiver sources."""

from typing import Any, Dict, List

from .base import SignalSource
from .live_ringbuffer import LiveRingBufferSource
from .offline_file import OfflineFileSource


class SourceRegistry:
    def __init__(self) -> None:
        self.offline = OfflineFileSource()
        self.live_default = LiveRingBufferSource()
        self._sources: Dict[str, SignalSource] = {
            self.offline.source_id: self.offline,
            self.live_default.source_id: self.live_default,
        }

    def register(self, source: SignalSource) -> None:
        self._sources[source.source_id] = source

    def get(self, source_id: str) -> SignalSource:
        if source_id not in self._sources:
            raise KeyError(f"Unknown signal source: {source_id}")
        return self._sources[source_id]

    def list_sources(self) -> List[Dict[str, Any]]:
        return [src.get_status() for src in self._sources.values()]
