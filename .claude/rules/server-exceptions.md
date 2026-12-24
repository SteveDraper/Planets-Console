---
paths:
  - "packages/api/**/*.py"
  - "packages/bff/**/*.py"
---

# Server Exception Handling (API & BFF)

These rules apply to both the Core REST API (`packages/api`) and the BFF (`packages/bff`). They ensure a consistent exception hierarchy and that every HTTP endpoint returns the correct status and never leaks unexpected errors.

## 1. Package exception hierarchy

- All exceptions **raised by the package code** must inherit from the package root:
  - **Core API**: `CoreAPIError` (defined in `api.exceptions`)
  - **BFF**: `BFFError` (in `bff.errors`)
- Both roots inherit from a common base `PlanetsConsoleError` (defined in `api.exceptions`), which defines the contract for HTTP status mapping.
- `api.exceptions` is transport-free. `api.errors` re-exports its classes and adds the FastAPI handler, so importing `api.errors` loads FastAPI.
- Each exception class has an **`http_error`** attribute (default `500`) that is the HTTP status code returned when that exception is caught by the app handler. Override it as a **class-level constant** in descendant classes (e.g. `NotFoundError.http_error = 404`), or pass `http_error=` to the constructor for one-off overrides where the base allows it.

Example (Core API):

```python
from api.exceptions import CoreAPIError

class NotFoundError(CoreAPIError):
    http_error = 404

class ValidationError(CoreAPIError):
    http_error = 422
```

Example (BFF):

```python
from bff.errors import BFFError

class BadRequestError(BFFError):
    http_error = 400
```

- Do not raise raw `Exception` or other non-package exceptions for expected error cases; use the package root or a descendant so the handler can return the correct status.

## 2. Global exception handler

- Each app (Core API and BFF) must register a **single global exception handler** that catches **all** unhandled exceptions. This is done with FastAPI’s `app.add_exception_handler(Exception, handler)`.
- Use the shared factory from `api.errors`: `make_http_exception_handler(root_exception_cls)`. The Core API passes `CoreAPIError`, the BFF passes `BFFError`.
- Behaviour of the handler:
  - If the exception is an instance of the package root (or a descendant): return a JSON response with **status code = `exc.http_error`** and body `{"detail": client_error_detail(exc)}` (section 4).
  - For **any other** exception: **log at ERROR level** with full stack trace and request details (URL, method, path, query params), then return **500** with a generic body (e.g. `{"detail": "Internal server error"}`). Do not re-raise or expose internal details to the client.

Registration is already done in `api.app` and `bff.app`; when adding new sub-apps or routers, ensure they are attached to an app that has this handler registered (or register the same handler on that app).

## 3. BFF import surface for exceptions

- The BFF may import from `api.errors` for `PlanetsConsoleError`, `make_http_exception_handler`, `client_error_detail`, `log_withheld_error`, `INTERNAL_ERROR_DETAIL`, and any exception base needed to define `BFFError`. For every other `api` import, follow the allowed import surface in `.claude/rules/bff.md`.

## 4. What the user sees

`str(error)` is the internal message, for logs, tracebacks, the diagnostics failure list and MCP agents. It names the ids that identify the failure. Text for the SPA or a REST client comes from `client_error_detail(error, fallback)` in `api.exceptions` and nowhere else; never send `str(error)` to a client.

- `client_error_detail` returns the error's `client_detail` when set, else a package error's own message, else `fallback`.
- An error whose message holds a perspective, a player id, a compute scope key or a storage path sets `client_detail`: on the class when the type is always internal, else at the raise. The text says what failed without the slot number, such as `Turn 5 is not stored.` Reuse the shared texts in `api.exceptions` and `api.storage.client_details`. `StoreService` errors are exempt when the only path they hold is the one the `/store` caller sent.
- `client_error_detail` is pure. The caller logs the error once with `log_withheld_error`, which does nothing when the client was shown the error's own message. A caller whose error is already logged does not log it again.
- Add a new error of this kind to the table in `packages/api/tests/test_client_error_text.py`.
