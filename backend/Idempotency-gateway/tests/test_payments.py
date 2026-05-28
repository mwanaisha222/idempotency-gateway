from __future__ import annotations

import threading
import time
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app


TEST_TMP_ROOT = Path("test_artifacts")
TEST_TMP_ROOT.mkdir(exist_ok=True)


@contextmanager
def build_client(delay: float = 0.2, ttl: int = 86400) -> TestClient:
    db_path = (TEST_TMP_ROOT / f"{uuid4().hex}.db").resolve()
    app = create_app(
        Settings(
            database_path=str(db_path),
            processing_delay_seconds=delay,
            idempotency_ttl_seconds=ttl,
            in_flight_poll_interval_seconds=0.01,
        )
    )
    try:
        with TestClient(app) as client:
            yield client
    finally:
        if db_path.exists():
            db_path.unlink()
        wal_path = db_path.with_name(f"{db_path.name}-wal")
        shm_path = db_path.with_name(f"{db_path.name}-shm")
        if wal_path.exists():
            wal_path.unlink()
        if shm_path.exists():
            shm_path.unlink()


def test_first_request_processes_payment() -> None:
    with build_client() as client:
        response = client.post(
            "/process-payment",
            headers={"Idempotency-Key": "pay-123"},
            json={"amount": 100, "currency": "GHS"},
        )

    assert response.status_code == 201
    assert response.json() == {
        "message": "Charged 100 GHS",
        "idempotency_key": "pay-123",
    }
    assert "X-Cache-Hit" not in response.headers


def test_duplicate_request_returns_cached_response_without_delay() -> None:
    with build_client(delay=0.15) as client:
        first_started = time.perf_counter()
        first_response = client.post(
            "/process-payment",
            headers={"Idempotency-Key": "pay-456"},
            json={"amount": 100, "currency": "GHS"},
        )
        first_duration = time.perf_counter() - first_started

        second_started = time.perf_counter()
        second_response = client.post(
            "/process-payment",
            headers={"Idempotency-Key": "pay-456"},
            json={"amount": 100, "currency": "GHS"},
        )
        second_duration = time.perf_counter() - second_started

    assert first_response.status_code == 201
    assert second_response.status_code == 201
    assert second_response.json() == first_response.json()
    assert second_response.headers["X-Cache-Hit"] == "true"
    assert first_duration >= 0.14
    assert second_duration < 0.08


def test_same_key_with_different_body_is_rejected() -> None:
    with build_client() as client:
        client.post(
            "/process-payment",
            headers={"Idempotency-Key": "pay-789"},
            json={"amount": 100, "currency": "GHS"},
        )

        response = client.post(
            "/process-payment",
            headers={"Idempotency-Key": "pay-789"},
            json={"amount": 500, "currency": "GHS"},
        )

    assert response.status_code == 409
    assert response.json() == {
        "detail": "Idempotency key already used for a different request body."
    }


def test_in_flight_duplicate_waits_for_original_response() -> None:
    with build_client(delay=0.25) as client:
        results: dict[str, object] = {}
        ready = threading.Event()

        def send_first_request() -> None:
            ready.set()
            results["first"] = client.post(
                "/process-payment",
                headers={"Idempotency-Key": "pay-321"},
                json={"amount": 100, "currency": "GHS"},
            )

        worker = threading.Thread(target=send_first_request)
        worker.start()
        ready.wait()
        time.sleep(0.05)

        second_started = time.perf_counter()
        second_response = client.post(
            "/process-payment",
            headers={"Idempotency-Key": "pay-321"},
            json={"amount": 100, "currency": "GHS"},
        )
        second_duration = time.perf_counter() - second_started
        worker.join()

    first_response = results["first"]
    assert first_response.status_code == 201
    assert second_response.status_code == 201
    assert second_response.json() == first_response.json()
    assert second_response.headers["X-Cache-Hit"] == "true"
    assert second_duration >= 0.18


def test_expired_idempotency_key_can_be_reused() -> None:
    with build_client(delay=0.05, ttl=1) as client:
        first_response = client.post(
            "/process-payment",
            headers={"Idempotency-Key": "pay-expired"},
            json={"amount": 50, "currency": "USD"},
        )
        time.sleep(1.1)
        second_response = client.post(
            "/process-payment",
            headers={"Idempotency-Key": "pay-expired"},
            json={"amount": 50, "currency": "USD"},
        )

    assert first_response.status_code == 201
    assert second_response.status_code == 201
    assert "X-Cache-Hit" not in second_response.headers


def test_missing_idempotency_key_is_rejected() -> None:
    with build_client() as client:
        response = client.post(
            "/process-payment",
            json={"amount": 100, "currency": "GHS"},
        )

    assert response.status_code == 400
    assert response.json() == {"detail": "Idempotency-Key header is required."}
