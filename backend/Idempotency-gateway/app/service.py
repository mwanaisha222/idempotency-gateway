from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any


class IdempotencyConflictError(Exception):
    """Raised when a key is reused for a different payload."""


@dataclass
class StoredResponse:
    status_code: int
    body: dict[str, Any]
    cache_hit: bool


class IdempotencyService:
    def __init__(
        self,
        connection: sqlite3.Connection,
        processing_delay_seconds: float,
        idempotency_ttl_seconds: int,
        in_flight_poll_interval_seconds: float,
    ) -> None:
        self.connection = connection
        self.processing_delay_seconds = processing_delay_seconds
        self.idempotency_ttl_seconds = idempotency_ttl_seconds
        self.in_flight_poll_interval_seconds = in_flight_poll_interval_seconds
        self._db_lock = threading.RLock()

    def process_payment(self, idempotency_key: str, payload: dict[str, Any]) -> StoredResponse:
        payload_hash = self._hash_payload(payload)
        now = self._utcnow()

        existing = self._get_active_record(idempotency_key, now)
        if existing is not None:
            return self._handle_existing_record(existing, payload_hash, idempotency_key, now)

        if self._try_create_processing_record(idempotency_key, payload_hash, now):
            return self._run_processing(idempotency_key, payload)

        existing = self._get_active_record(idempotency_key, now)
        if existing is None:
            return self.process_payment(idempotency_key, payload)
        return self._handle_existing_record(existing, payload_hash, idempotency_key, now)

    def _handle_existing_record(
        self,
        record: sqlite3.Row,
        payload_hash: str,
        idempotency_key: str,
        now: datetime,
    ) -> StoredResponse:
        if record["request_hash"] != payload_hash:
            raise IdempotencyConflictError(
                "Idempotency key already used for a different request body."
            )

        if record["status"] == "COMPLETED":
            return StoredResponse(
                status_code=record["status_code"],
                body=json.loads(record["response_body"]),
                cache_hit=True,
            )

        return self._wait_for_completion(idempotency_key, payload_hash, now)

    def _run_processing(self, idempotency_key: str, payload: dict[str, Any]) -> StoredResponse:
        time.sleep(self.processing_delay_seconds)

        amount = self._format_amount(payload["amount"])
        body = {
            "message": f"Charged {amount} {payload['currency'].upper()}",
            "idempotency_key": idempotency_key,
        }
        status_code = 201

        now = self._utcnow()
        with self._db_lock:
            self.connection.execute(
                """
                UPDATE idempotency_records
                SET status = ?, status_code = ?, response_body = ?, updated_at = ?
                WHERE idempotency_key = ?
                """,
                ("COMPLETED", status_code, json.dumps(body), now.isoformat(), idempotency_key),
            )
            self.connection.commit()
        return StoredResponse(status_code=status_code, body=body, cache_hit=False)

    def _wait_for_completion(
        self,
        idempotency_key: str,
        payload_hash: str,
        started_at: datetime,
    ) -> StoredResponse:
        while True:
            record = self._get_active_record(idempotency_key, self._utcnow())
            if record is None:
                time.sleep(self.in_flight_poll_interval_seconds)
                continue

            if record["request_hash"] != payload_hash:
                raise IdempotencyConflictError(
                    "Idempotency key already used for a different request body."
                )

            if record["status"] == "COMPLETED":
                return StoredResponse(
                    status_code=record["status_code"],
                    body=json.loads(record["response_body"]),
                    cache_hit=True,
                )

            if (self._utcnow() - started_at).total_seconds() > max(
                self.processing_delay_seconds * 10, 30
            ):
                raise TimeoutError("Timed out waiting for the original request to finish.")

            time.sleep(self.in_flight_poll_interval_seconds)

    def _try_create_processing_record(
        self, idempotency_key: str, payload_hash: str, now: datetime
    ) -> bool:
        expires_at = now + timedelta(seconds=self.idempotency_ttl_seconds)
        try:
            with self._db_lock:
                self.connection.execute(
                    """
                    INSERT INTO idempotency_records (
                        idempotency_key, request_hash, status, status_code, response_body,
                        created_at, updated_at, expires_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        idempotency_key,
                        payload_hash,
                        "PROCESSING",
                        None,
                        None,
                        now.isoformat(),
                        now.isoformat(),
                        expires_at.isoformat(),
                    ),
                )
                self.connection.commit()
            return True
        except sqlite3.IntegrityError:
            return False

    def _get_active_record(self, idempotency_key: str, now: datetime) -> sqlite3.Row | None:
        with self._db_lock:
            row = self.connection.execute(
                """
                SELECT idempotency_key, request_hash, status, status_code, response_body, expires_at
                FROM idempotency_records
                WHERE idempotency_key = ?
                """,
                (idempotency_key,),
            ).fetchone()

        if row is None:
            return None

        expires_at = datetime.fromisoformat(row["expires_at"])
        if expires_at > now:
            return row

        with self._db_lock:
            self.connection.execute(
                "DELETE FROM idempotency_records WHERE idempotency_key = ? AND expires_at = ?",
                (idempotency_key, row["expires_at"]),
            )
            self.connection.commit()
        return None

    @staticmethod
    def _hash_payload(payload: dict[str, Any]) -> str:
        canonical_payload = json.dumps(payload, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical_payload.encode("utf-8")).hexdigest()

    @staticmethod
    def _format_amount(amount: float) -> str:
        if float(amount).is_integer():
            return str(int(amount))
        return f"{amount:.2f}".rstrip("0").rstrip(".")

    @staticmethod
    def _utcnow() -> datetime:
        return datetime.now(UTC)
