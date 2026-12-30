# Functional documentation

A calculator API with a shared history. It answers under `/api/v1` and `/api/eks/v1`. The contract is in [openapi.yaml](openapi.yaml).

## Access

Every request needs a Cognito ID token: `Authorization: Bearer <token>`. The load balancer checks it before the request reaches the application. A request without a valid token gets the load balancer's own 401, which is not the JSON error shape. The CORS preflight (`OPTIONS`) needs no token. One web origin is allowed per environment.

## Operations

`POST add`, `sub`, `mul`, `div` with the body `{"a": ..., "b": ...}`.

- Operands are numbers or numeric strings. Each must be finite, between -1e15 and 1e15, with at most 15 decimal places.
- The arithmetic is decimal. Numbers come back as text, so no precision is lost.
- The body is at most 4096 bytes.
- The answer has `calculation_id`, `operation`, `a`, `b`, `result` and `backend` (`eks`).
- The calculation is saved before the answer is sent. If it cannot be saved, the request fails.

## History

`GET history` returns calculations, newest first. All users see the same history.

- `limit` defaults to 20. Larger values are cut to 100. Values below 1 or not integers are rejected.
- `next_cursor` is `null` on the last page. Send it back as `cursor` to get the next page.
- A cursor that the system did not issue is rejected.

## CSV upload

There is no upload route. An operator puts the file in the ingestion bucket as `incoming/<name>.csv`.

```
operation,operand_a,operand_b,occurred_at
add,1,2,2026-01-01T00:00:00Z
```

- At most 5 MB, UTF-8. The name starts with a letter or digit and uses letters, digits, `.`, `_` and `-` (up to 128 characters).
- `occurred_at` is in UTC (`Z` or `+00:00`). The system computes the result.
- A row is identified by its content. The same row is stored once, even if the file is sent again.
- Invalid rows are listed in `reports/<name>.csv.txt` (up to 1,000). The valid rows are saved and the file moves to `processed/`.
- A file with a wrong header, wrong format or too large moves to `rejected/`, with a report and an alert.
- A key outside this pattern is ignored and alerted.
- If saving fails, the file stays in `incoming/` and is retried. Rows already saved are skipped. After three attempts the message goes to the dead-letter queue.

## Errors

```
{"error": {"code": "...", "message": "...", "request_id": "..."}}
```

| Status | Code | Case |
|---|---|---|
| 400 | `VALIDATION_ERROR` | Bad body, operand, `limit` or `cursor` |
| 400 | `DIVISION_BY_ZERO` | `div` with `b` = 0 |
| 404 | `NOT_FOUND` | Unknown route inside the application |
| 405 | `METHOD_NOT_ALLOWED` | Wrong method on a route |
| 500 | `INTERNAL_ERROR` | Anything unexpected; no internal detail |

Paths with no route get the load balancer's 404.

## Alerts

The owner gets an e-mail for internal errors, rejected files and alarms. Application errors are limited to one e-mail per error type every 5 minutes per pod.

## Data stores

The history lives in PostgreSQL or, in `dev` only, in DynamoDB. The API is the same.

| Behavior | PostgreSQL | DynamoDB |
|---|---|---|
| A CSV batch of 500 rows fails | Nothing of the batch is saved | Part of it may be saved; the retry completes it |
| Sending the same rows again | No duplicates | No duplicates |
| History after changing store | Not copied | Not copied |

## Google Cloud version

The same calculator for Google Cloud. **It is built and tested only locally; it has never been deployed.** Everything above applies to it, with these differences:

| Subject | On Google Cloud |
|---|---|
| Prefixes | `/api/v1` and `/api/gke/v1`. `/api/eks/v1` does not exist |
| `backend` in the answer | `gke` |
| Users | The same Cognito users and tokens |
| Request without a valid token | The application itself answers 401 in the JSON error shape, with the code `UNAUTHORIZED` |
| Cognito cannot be reached and no copy of its keys is valid | 503 `SERVICE_UNAVAILABLE`, with an alert. The request is never accepted |
| Wrong route or method | An unknown path gets the 404 of the load balancer. A wrong method, without a token, gets 401 |
| CSV file whose saving fails | Set aside after **five** attempts, not three: the minimum of the Google queue. The count is approximate |
| Alerts | The limit of one e-mail every 5 minutes is for all the internal errors together, not for each type |
| Data stores | Firestore in `dev`, PostgreSQL in `prod`. A CSV batch behaves as in the table above: Firestore like DynamoDB |
| Encryption of the `dev` history | At rest, managed by Google |

The history of each cloud is its own; nothing is copied between them. The removal of `dev` keeps the Firestore history. Deleting it is a separate step of the [Google runbook](runbook-gcp.md#delete-the-history-too).

## Removing the environment

`dev` can be destroyed. PostgreSQL history, uploaded files and images are deleted with it. The DynamoDB history table and its key are kept, and the next deployment uses them again. See the [runbook](technical.md#runbook).
