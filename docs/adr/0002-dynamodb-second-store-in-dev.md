# ADR 0002: DynamoDB as a second data store in dev

Status: Accepted (2026-12-23).

## Context

PostgreSQL with its proxy costs money every hour, also without traffic. `dev` is used little. The domain reaches the store through one port, so a second adapter is possible.

## Decision

- `DATA_STORE` selects `postgres` (default) or `dynamodb`. DynamoDB is for `dev` only, with CloudFormation or with Terraform (unit `history`, amendment of 2026-12-30). `prod` stays on PostgreSQL. See [ADR 0001](0001-terraform-central-blocks.md).
- The table and its key live in a `history` stack that the destroy does not touch.
- The `database` stack is reduced, not deleted: the cursor secret lives there and both modes need it.
- A normal deployment never removes PostgreSQL. A separate run removes it, after a store test.
- History is not copied between stores.

## Consequences

- The daily cost of `dev` goes down once PostgreSQL is removed.
- All history rows share one partition: about 500 rows per second.
- A CSV batch is not all or nothing; a retry completes it.
- Returning to PostgreSQL gives an empty database. That path is not proven.
- The table, its key and two alarms stay after returning.

## Alternatives considered

- **Delete the `database` stack and import the cursor secret elsewhere.** Manual work on a live secret.
- **`BatchWriteItem`.** No conditions, so it overwrites rows and cannot count new ones.
- **Several history partitions.** Every read would have to merge them.
