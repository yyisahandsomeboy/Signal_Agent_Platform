"""Abstract SignalSource contract (4-method interface for future real-time hardware receivers)."""

from abc import ABC, abstractmethod
from typing import Any, Dict, Optional

from core.storage import PlatformStore


class SignalSource(ABC):
    source_id: str
    source_kind: str  # offline_file | live_snapshot
    label: str

    @abstractmethod
    def get_status(self) -> Dict[str, Any]:
        """Return device/source readiness, sample rate, RF tuning, buffer health, and overflow count."""

    @abstractmethod
    def get_telemetry(self) -> Dict[str, Any]:
        """Return low-rate fast-path summary (downsampled PSD, RMS, noise floor, burst triggers)."""

    @abstractmethod
    def configure(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Update receiver tuning or trigger thresholds (raise ValueError if unsupported/invalid)."""

    @abstractmethod
    def freeze_snapshot(
        self,
        store: PlatformStore,
        *,
        duration_ms: float = 4.0,
        trigger_reason: str = "operator_manual",
        label: Optional[str] = None,
        protocol_hint: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Freeze a bounded IQ window from the source into an immutable Capture record."""
