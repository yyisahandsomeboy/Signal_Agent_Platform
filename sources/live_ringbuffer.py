"""Reference Live Receiver / SDR Ring-Buffer Source Adapter.

Demonstrates the exact fast-path telemetry + slow-path immutable Capture Snapshot
architecture for integrating real-time hardware receivers (USRP / BladeRF / FPGA /
ZeroMQ) without ever placing the LLM agent on the GB/s raw IQ hot path.

To attach real hardware later:
  Subclass `LiveRingBufferSource` (or register another `SignalSource`) and replace
  `_read_ring_buffer_iq(n_samples)` and `_sample_fast_telemetry()` with reads from
  your C++ / UHD / ZeroMQ / shared-memory capture daemon.
"""

import array
import math
from pathlib import Path
import random
import time
from typing import Any, Dict, Optional

from core.contracts import utc_now
from core.paths import SNAPSHOTS_DIR
from core.storage import PlatformStore
from .base import SignalSource


class LiveRingBufferSource(SignalSource):
    source_id = "live_sdr_sim"
    source_kind = "live_snapshot"
    label = "实时接收机环形缓冲接口 (参考仿真源 · 预留 USRP/ZeroMQ 替换位)"

    def __init__(
        self,
        *,
        sample_rate_hz: float = 20_000_000.0,
        center_freq_hz: float = 2_440_000_000.0,
        rf_gain_db: float = 32.0,
        ring_buffer_ms: float = 2000.0,
        trigger_threshold_db: float = 10.0,
    ):
        self.sample_rate_hz = float(sample_rate_hz)
        self.center_freq_hz = float(center_freq_hz)
        self.rf_gain_db = float(rf_gain_db)
        self.ring_buffer_ms = float(ring_buffer_ms)
        self.trigger_threshold_db = float(trigger_threshold_db)
        self.overflow_count = 0
        self.snapshot_seq = 0
        self._rng = random.Random(20261208)

    def get_status(self) -> Dict[str, Any]:
        return {
            "source_id": self.source_id,
            "source_kind": self.source_kind,
            "label": self.label,
            "online": True,
            "is_simulated": True,
            "sample_rate_hz": self.sample_rate_hz,
            "center_freq_hz": self.center_freq_hz,
            "rf_gain_db": self.rf_gain_db,
            "ring_buffer_ms": self.ring_buffer_ms,
            "trigger_threshold_db": self.trigger_threshold_db,
            "overflow_count": self.overflow_count,
            "snapshots_taken": self.snapshot_seq,
        }

    def configure(self, params: Dict[str, Any]) -> Dict[str, Any]:
        if "sample_rate_hz" in params:
            fs = float(params["sample_rate_hz"])
            if not (1e4 <= fs <= 1e9):
                raise ValueError("sample_rate_hz 超出合法范围 (10 kS/s ~ 1 GS/s)")
            self.sample_rate_hz = fs
        if "center_freq_hz" in params:
            fc = float(params["center_freq_hz"])
            if not (0.0 <= fc <= 40e9):
                raise ValueError("center_freq_hz 超出合法范围 (0 ~ 40 GHz)")
            self.center_freq_hz = fc
        if "rf_gain_db" in params:
            g = float(params["rf_gain_db"])
            if not (-20.0 <= g <= 90.0):
                raise ValueError("rf_gain_db 超出合法范围 (-20 ~ 90 dB)")
            self.rf_gain_db = g
        if "trigger_threshold_db" in params:
            self.trigger_threshold_db = float(params["trigger_threshold_db"])
        return self.get_status()

    def get_telemetry(self) -> Dict[str, Any]:
        """Fast-path low-bandwidth telemetry (64-bin PSD + burst energy metrics)."""
        bins = 64
        bw_mhz = self.sample_rate_hz / 1e6
        noise_floor = -108.0
        psd = []
        burst_active = (int(time.time()) % 3) != 0
        for idx in range(bins):
            f_norm = (idx / (bins - 1)) - 0.5
            env = 16.0 * math.exp(-((f_norm / 0.32) ** 8)) if burst_active else 1.5
            val = noise_floor + env + self._rng.gauss(0.0, 0.9)
            psd.append(round(val, 2))
        peak = max(psd)
        est_snr = round(peak - noise_floor, 2)
        return {
            "source_id": self.source_id,
            "timestamp_utc": utc_now(),
            "sample_rate_hz": self.sample_rate_hz,
            "center_freq_hz": self.center_freq_hz,
            "freq_min_mhz": round(-bw_mhz / 2.0, 3),
            "freq_max_mhz": round(bw_mhz / 2.0, 3),
            "noise_floor_dbfs": noise_floor,
            "peak_dbfs": peak,
            "est_snr_db": est_snr,
            "clipping_ratio": 0.0,
            "overflow_count": self.overflow_count,
            "trigger_fired": est_snr >= self.trigger_threshold_db,
            "psd_bins_64": psd,
        }

    def _read_ring_buffer_iq(self, n_samples: int) -> bytes:
        """Synthesize a clean complex64 baseband burst with periodic preamble (lag=128) for testing.

        Replace this method with a real ring-buffer read when connecting physical SDR hardware.
        """
        # Pure stdlib complex64 interleaved float32 (I0, Q0, I1, Q1, ...) so zero deps required
        period = 128
        prng = random.Random(128001)
        preamble = [
            (0.7071 if prng.random() > 0.5 else -0.7071, 0.7071 if prng.random() > 0.5 else -0.7071)
            for _ in range(period)
        ]
        buf = array.array("f")
        # Include 8 repeated preamble segments + wideband QPSK-like payload + light noise
        rng = random.Random(self.snapshot_seq + 9001)
        for n in range(n_samples):
            if n < period * 8:
                re, im = preamble[n % period]
                re *= 0.55
                im *= 0.55
            else:
                re = 0.35 if rng.random() > 0.5 else -0.35
                im = 0.35 if rng.random() > 0.5 else -0.35
            buf.append(re + rng.gauss(0.0, 0.06))
            buf.append(im + rng.gauss(0.0, 0.06))
        return buf.tobytes()

    def freeze_snapshot(
        self,
        store: PlatformStore,
        *,
        duration_ms: float = 2.0,
        trigger_reason: str = "operator_manual",
        label: Optional[str] = None,
        protocol_hint: Optional[str] = None,
    ) -> Dict[str, Any]:
        dur = max(0.1, min(float(duration_ms), 100.0))
        # Cap synthetic sample count cleanly for instant prototype responsiveness while keeping real fs
        n_samples = int(min(max(2048, round(self.sample_rate_hz * dur / 1000.0)), 65536))
        self.snapshot_seq += 1
        SNAPSHOTS_DIR.mkdir(parents=True, exist_ok=True)
        ts_slug = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
        fname = f"snap-{self.source_id}-{ts_slug}-{self.snapshot_seq:04d}.cf32"
        out_path = SNAPSHOTS_DIR / fname
        out_path.write_bytes(self._read_ring_buffer_iq(n_samples))

        captured_at = utc_now()
        return store.upsert_capture(
            path=out_path,
            label=label or f"实时快照 #{self.snapshot_seq} ({self.center_freq_hz / 1e6:.2f} MHz)",
            input_level="raw_iq",
            fmt="cf32le",
            sample_rate_hz=self.sample_rate_hz,
            metadata_source="live_source",
            source_kind="live_snapshot",
            source_id=self.source_id,
            captured_at_utc=captured_at,
            rf_meta={
                "center_freq_hz": self.center_freq_hz,
                "rf_gain_db": self.rf_gain_db,
                "bandwidth_hz": self.sample_rate_hz,
                "overflow_count": self.overflow_count,
                "sample_count": n_samples,
            },
            trigger_meta={
                "reason": trigger_reason,
                "requested_duration_ms": dur,
                "actual_samples": n_samples,
                "trigger_threshold_db": self.trigger_threshold_db,
            },
            protocol_hint=protocol_hint,
        )
