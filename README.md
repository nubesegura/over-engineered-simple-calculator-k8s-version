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
pip install -r scripts/requirements-dev.txt cfn-lint==1.48.1
cfn-lint --regions us-east-2 -- aws/templates/*.yaml
python -m pytest scripts/tests chart src/backend/calculator_core/tests --cov=scripts
ruff check scripts && ruff format --check scripts && mypy --config-file pyproject.toml scripts
```

Workflows: `ci.yml` (quality gates), `custom-rules-scan.yml` (organization Checkov rules), `deploy-dev.yml`,
`deploy-prod.yml` (dry run first, main only) and `deploy.yml` (reusable), `destroy.yml` (dev only, calculator stacks only). Actions are pinned by
commit SHA; AWS access is OIDC only.
