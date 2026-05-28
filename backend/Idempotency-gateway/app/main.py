from __future__ import annotations

import sqlite3
from contextlib import asynccontextmanager

from fastapi import FastAPI, Header, HTTPException, Request, Response, status

from app.config import Settings
from app.database import create_connection, initialize_database
from app.models import ErrorResponse, PaymentRequest, PaymentResponse
from app.service import IdempotencyConflictError, IdempotencyService


def create_app(settings: Settings | None = None) -> FastAPI:
    app_settings = settings or Settings()

    @asynccontextmanager
    async def lifespan(application: FastAPI):
        connection = create_connection(app_settings.database_path)
        initialize_database(connection)
        application.state.connection = connection
        application.state.idempotency_service = IdempotencyService(
            connection=connection,
            processing_delay_seconds=app_settings.processing_delay_seconds,
            idempotency_ttl_seconds=app_settings.idempotency_ttl_seconds,
            in_flight_poll_interval_seconds=app_settings.in_flight_poll_interval_seconds,
        )
        yield
        connection.close()

    application = FastAPI(
        title="Idempotency Gateway",
        version="1.0.0",
        lifespan=lifespan,
        description="A pay-once payment processing API with replay protection.",
    )

    @application.get("/health")
    def healthcheck() -> dict[str, str]:
        return {"status": "ok"}

    @application.post(
        "/process-payment",
        response_model=PaymentResponse,
        responses={
            409: {"model": ErrorResponse},
            422: {"model": ErrorResponse},
            500: {"model": ErrorResponse},
        },
        status_code=status.HTTP_201_CREATED,
    )
    def process_payment(
        request: Request,
        payment: PaymentRequest,
        response: Response,
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ) -> PaymentResponse:
        if not idempotency_key:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Idempotency-Key header is required.",
            )

        service: IdempotencyService = request.app.state.idempotency_service

        try:
            result = service.process_payment(idempotency_key=idempotency_key, payload=payment.model_dump())
        except IdempotencyConflictError as exc:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
        except TimeoutError as exc:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail=str(exc),
            ) from exc
        except sqlite3.Error as exc:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="A database error occurred while handling the request.",
            ) from exc

        if result.cache_hit:
            response.headers["X-Cache-Hit"] = "true"

        response.status_code = result.status_code
        return PaymentResponse(**result.body)

    return application


app = create_app()
