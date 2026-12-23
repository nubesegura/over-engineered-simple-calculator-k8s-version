# over-engineered-simple-calculator-k8s-version

A deliberately over-engineered calculator backend on Amazon EKS, the Kubernetes sibling of the `sls` and `ecs`
versions. It is the first application of the shared platform cluster (`nubesegura-aws-eks-platform`): the platform
owns the network, the cluster, the add-ons and the Argo CD capability; this repository owns the application
(context `oecalc`): database, proxy, rotation, registry, storage, identities, alarms and the Helm chart. The proxy target is its own
stack (`proxytarget`), deployed after the load balancer exists.

Status: the application files, scripts, workflows and tests are moved here (milestone M4); this file is completed by
the closing stage.

## Layout

```
src/                         backend, rotation function
chart/                       Helm chart of the application
aws/templates/               CloudFormation / SAM units of the application, stacks.json
aws/parameters/              dev.json, prod.json (per-environment differences only)
aws/samconfig.toml
scripts/                     deployment scripts (cfn_deploy, contract_check, gitops_values, backend_registry,
                             release_record, post_destroy_check, ...) and their tests
.github/workflows/           ci.yml, custom-rules-scan.yml, deploy-dev.yml, deploy-prod.yml, deploy.yml, destroy.yml
```

Platform values reach the application only through the SSM parameters `/platform/<env>/...`; the release is recorded
in the configuration repository of the environment (`nubesegura-gitops-dev`, `nubesegura-gitops-prod`) through a
GitHub App token. No secret, account number, ARN with an account or email address is stored in this repository.

## Checks (same commands as the CI, from the repository root, on Linux)

```
bash scripts/ci_local.sh            # every job of ci.yml (iac python-core chart image terraform); tools and variables in the script header
```

Workflows: `ci.yml` (quality gates), `custom-rules-scan.yml` (organization Checkov rules), `deploy-dev.yml`,
`deploy-prod.yml` (dry run first, main only) and `deploy.yml` (reusable), `destroy.yml` (dev only, calculator stacks only). Actions are pinned by
commit SHA; AWS access is OIDC only.

Deploy DEV takes a `mode` input (`deploy` or `review-only`). The GitHub variable `IAC_TOOL` of `dev` picks the tool:
unset or `cloudformation`, or `terraform` (`aws/terraform/`); `prod` uses CloudFormation only. Destroy DEV uses the tool that
owns `dev`.

### Data store

The GitHub variable `DATA_STORE` of `dev` picks where the history is stored: unset or `postgres` (default), or `dynamodb`. DynamoDB is
only for `dev` with CloudFormation; `prod` and Terraform use PostgreSQL. The switch has not been run in `dev` yet.

- Deploy DEV with `dynamodb` adds the `history` stack (table and its key). It never removes PostgreSQL. The pods change only after the
  platform workflow `register-app` runs; history is not copied from one store to the other.
- Destroy DEV has a `scope` input: `environment` (default) removes the calculator stacks of dev; `unused-store` removes only PostgreSQL
  while dev runs on DynamoDB, and loses its history. Both start in `plan` mode.
- The `history` stack is kept on purpose by Destroy DEV, and the next deployment uses it again.
