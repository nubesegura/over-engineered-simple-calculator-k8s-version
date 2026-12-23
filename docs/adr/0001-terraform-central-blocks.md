# ADR 0001: Terraform as a second deployment path for dev

Status: Accepted (2026-12-23).

## Context

The infrastructure of the application is deployed with CloudFormation. The other versions of the calculator can also be deployed with Terraform and
Terragrunt on a shared repository of generic blocks. Having both paths here lets them be compared on the same workload.

The cluster, its network, Argo CD and the load balancer controller belong to the platform repository and are not part of this decision.

## Decision

- `IAC_TOOL` selects the tool in `dev`. Without it, CloudFormation is used. `prod` is deployed with CloudFormation only.
- Nine Terragrunt units replace the nine stacks one by one. Values pass between units as outputs.
- Generic resources come from `nubesegura-terraform-modules`, pinned by exact tag and commit. RDS Proxy and a few single resources stay in this repository.
- Both paths read the same environment values and use the same resource names. One tool owns `dev` at a time, and a check stops a run that finds the other one.
- Changing tool means destroying `dev` and creating it again. Its data is not kept.
- The first value of the two secrets is written by the pipeline, only when there is none. Terraform never manages a secret value.
- The pipeline applies exactly the plan it checked and stops when a plan would delete or replace a resource.
- After registering the database in the proxy, the pipeline waits until it is available, as CloudFormation does by itself.

## Consequences

Image, chart and release through Argo CD are the same with both tools. The visible differences on the Terraform path are:

- alarm names start with `alrm-`;
- the master secret rotates every three days without a fixed window, and may rotate once right after the database is created;
- the rotation of the application secret is created after the first migration;
- every role carries the permissions boundary of the account;
- the parameters that only joined the stacks to each other do not exist;
- a failed deployment is not rolled back automatically: it is corrected with a new run, or by destroying and deploying `dev` again.

Two definitions of the same infrastructure must be kept equal. The CloudFormation path stays tested because `prod` and the way back depend on it.

## Alternatives considered

- **Import the existing resources into Terraform.** Keeps the data, but adds one-off work for an environment that is meant to be destroyed.
- **Run both versions at once.** Needs other names, a second database and a second registration in Argo CD.
- **Replace CloudFormation also in `prod`.** Discarded: `prod` stays on the default tool.
