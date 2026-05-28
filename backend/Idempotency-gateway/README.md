# Idempotency Gateway

A Python backend service that prevents duplicate payment processing by enforcing an `Idempotency-Key` contract on `POST /process-payment`.

## Architecture Diagram

```mermaid
flowchart TD
    A[Client sends POST /process-payment<br/>with Idempotency-Key] --> B{Header present?}
    B -- No --> C[Return 400 Bad Request]
    B -- Yes --> D[Hash canonical request body]
    D --> E[Look up key in SQLite]
    E --> F{Existing active record?}
    F -- No --> G[Insert PROCESSING record]
    G --> H[Simulate payment processing]
    H --> I[Persist COMPLETED response]
    I --> J[Return 201 Created]
    F -- Yes --> K{Same request hash?}
    K -- No --> L[Return 409 Conflict]
    K -- Yes --> M{Status COMPLETED?}
    M -- Yes --> N[Return saved response<br/>with X-Cache-Hit: true]
    M -- No --> O[Poll until first request completes]
    O --> N
```

## Tech Stack

- Python 3.11+
- FastAPI
- SQLite
- Pytest

## Setup Instructions

1. Create and activate a virtual environment:

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
```

2. Install dependencies:

```powershell
pip install -r requirements.txt
```

3. Start the server:

```powershell
python run.py
```

4. Open the API docs:

```text
http://127.0.0.1:8000/docs
```

## API Documentation

### `POST /process-payment`

Processes a payment exactly once per idempotency key within the configured replay window.

**Headers**

- `Idempotency-Key: <unique-string>` (required)

**Request body**

```json
{
  "amount": 100,
  "currency": "GHS"
}
```

**Success response: first request**

```http
HTTP/1.1 201 Created
Content-Type: application/json
```

```json
{
  "message": "Charged 100 GHS",
  "idempotency_key": "pay-001"
}
```

**Success response: duplicate request**

```http
HTTP/1.1 201 Created
X-Cache-Hit: true
Content-Type: application/json
```

```json
{
  "message": "Charged 100 GHS",
  "idempotency_key": "pay-001"
}
```

**Conflict response: same key, different body**

```http
HTTP/1.1 409 Conflict
Content-Type: application/json
```

```json
{
  "detail": "Idempotency key already used for a different request body."
}
```

**Validation response: missing header**

```http
HTTP/1.1 400 Bad Request
Content-Type: application/json
```

```json
{
  "detail": "Idempotency-Key header is required."
}
```

### `GET /health`

Simple health check endpoint.

```json
{
  "status": "ok"
}
```

## Example Requests

First request:

```powershell
curl -X POST "http://127.0.0.1:8000/process-payment" `
  -H "Content-Type: application/json" `
  -H "Idempotency-Key: pay-001" `
  -d "{\"amount\":100,\"currency\":\"GHS\"}"
```

Retry with the same key and body:

```powershell
curl -X POST "http://127.0.0.1:8000/process-payment" `
  -H "Content-Type: application/json" `
  -H "Idempotency-Key: pay-001" `
  -d "{\"amount\":100,\"currency\":\"GHS\"}"
```

Reuse the key with a different body:

```powershell
curl -X POST "http://127.0.0.1:8000/process-payment" `
  -H "Content-Type: application/json" `
  -H "Idempotency-Key: pay-001" `
  -d "{\"amount\":500,\"currency\":\"GHS\"}"
```

## Design Decisions

### 1. SQLite for persistence

I used SQLite instead of an in-memory dictionary so the service keeps idempotency records in a durable store and models how a real backend would coordinate requests around a shared data source.

### 2. Canonical request hashing

The request body is serialized into canonical JSON and hashed with SHA-256. This makes payload comparisons stable even if JSON key ordering changes on the client side.

### 3. In-flight duplicate handling

The first request inserts a `PROCESSING` record immediately. If another request with the same key arrives before completion, it sees that the original request is still active and waits for the final stored response instead of running the payment logic again.

### 4. Stored response replay

Successful responses are persisted with their original status code and returned verbatim on duplicates, along with `X-Cache-Hit: true`.

## The Developer's Choice

### Configurable idempotency TTL

I added an expiration window for idempotency records through `IDEMPOTENCY_TTL_SECONDS` (default: 24 hours).

Why this helps in a real fintech system:

- It prevents the idempotency table from growing forever.
- It defines a clear retry window for clients.
- It keeps replay protection practical without making key storage unbounded.

Once a record expires, the key can be reused as a brand-new request.

## Configuration

Environment variables:

- `DATABASE_PATH` - SQLite database path. Default: `idempotency_gateway.db`
- `PROCESSING_DELAY_SECONDS` - simulated payment delay. Default: `2`
- `IDEMPOTENCY_TTL_SECONDS` - replay protection window. Default: `86400`
- `IN_FLIGHT_POLL_INTERVAL_SECONDS` - polling interval for waiting duplicate requests. Default: `0.05`

## Running Tests

```powershell
pytest
```

The test suite covers:

- first successful payment processing
- response replay for duplicate requests
- key reuse with a different body
- concurrent in-flight duplicate handling
- idempotency key expiry
- missing header validation

## Project Structure

```text
app/
  config.py
  database.py
  main.py
  models.py
  service.py
tests/
  test_payments.py
requirements.txt
```
