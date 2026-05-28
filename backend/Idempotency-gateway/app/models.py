from __future__ import annotations

from pydantic import BaseModel, Field


class PaymentRequest(BaseModel):
    amount: float = Field(gt=0, description="Payment amount to charge.")
    currency: str = Field(min_length=3, max_length=3, description="ISO-like currency code.")


class PaymentResponse(BaseModel):
    message: str
    idempotency_key: str


class ErrorResponse(BaseModel):
    detail: str
