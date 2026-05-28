from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    database_path: str = os.getenv("DATABASE_PATH", "idempotency_gateway.db")
    processing_delay_seconds: float = float(os.getenv("PROCESSING_DELAY_SECONDS", "2"))
    idempotency_ttl_seconds: int = int(os.getenv("IDEMPOTENCY_TTL_SECONDS", "86400"))
    in_flight_poll_interval_seconds: float = float(
        os.getenv("IN_FLIGHT_POLL_INTERVAL_SECONDS", "0.05")
    )

