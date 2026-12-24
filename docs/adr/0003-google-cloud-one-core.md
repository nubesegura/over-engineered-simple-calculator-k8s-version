# ADR 0003: Google Cloud version with one shared core and Terraform

Status: Proposed (2026-12-24). It waits for the owner's approval. The code is built and tested only locally; nothing is deployed.

## Context

The calculator runs on AWS. A second version on Google Cloud must give the same API to the same users, and the AWS version must not change. The rules of this repository say one infrastructure tool per environment, and CloudFormation is the tool of AWS.

## Decision

- **One core.** Domain and application code are the same files for both clouds. `CLOUD_PROVIDER` (`aws` by default, or `gcp`) chooses the adapters before any cloud library is imported. Each cloud has its own image, without the libraries of the other.
- **One chart for the workloads.** `gcp/chart` wraps `chart/` and adds the route, the health checks and the Google settings. `chart/` got small branches whose default is AWS, and a test compares its result with the one from before.
- **A second tool, only for Google.** `gcp/` uses Terraform with Terragrunt, in `dev` and `prod`. AWS keeps CloudFormation. One tool owns each environment **of each cloud**.
- **Stores.** Firestore in `dev` and Cloud SQL for PostgreSQL in `prod`, for the same reason as [ADR 0002](0002-dynamodb-second-store-in-dev.md). The pipeline refuses any other combination.
- **Own prefix and name.** `/api/gke/v1` and `backend` = `gke`. `/api/v1` is common.
- The cluster, the network, the entrance and Argo CD belong to a Google platform repository, and the accounts and the trust of GitHub to a baseline repository. This one only creates what the calculator uses.

## Consequences

- A change of the core is tested once and reaches both versions.
- A change of `chart/` or of the settings must keep the AWS result equal; tests guard it.
- Two infrastructure languages must be known and kept.
- **Five attempts** for a CSV file instead of three: it is the minimum of the Google queue.
- The encryption at rest of the `dev` history is managed by Google. Changing it later needs a new database.
- History is not copied between clouds.
- Sign-in still depends on AWS, because the users are in Cognito.

## Alternatives considered

- **A separate repository with a copy of the core.** Two copies of the same rules drift apart.
- **CloudFormation for everything.** It does not manage Google Cloud.
- **Terraform also for AWS.** It exists for `dev`, on hold ([ADR 0001](0001-terraform-central-blocks.md)). This decision does not change that.
- **Cloud SQL also in `dev`.** It costs money every hour, also without traffic.
