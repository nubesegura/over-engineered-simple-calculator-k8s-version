# over-engineered-simple-calculator-k8s-version

A deliberately over-engineered calculator backend on Amazon EKS, the Kubernetes sibling of the `sls` and `ecs`
versions. It runs on the shared platform cluster (`nubesegura-aws-eks-platform`): the platform owns the network, the
cluster, the add-ons and Argo CD; this repository owns the application (context `oecalc`): data store, registry,
storage, identities, alarms and the Helm chart.

The history is stored in PostgreSQL (default, and `prod`) or in DynamoDB (`dev` only). `dev` runs on DynamoDB, switched
on 2026-12-24. The way back to PostgreSQL has not been run. `prod` has never been deployed.

## Documentation

- [Functional](docs/functional.md): operations, history, CSV upload, errors.
- [Technical and runbook](docs/technical.md): configuration, delivery, switching the store, destroy.
- [Architecture](docs/architecture.md): resources, security, cost, diagrams.
- [API](docs/openapi.yaml) and [decisions](docs/adr/README.md).

## Use

Send a Cognito ID token to the API:

```
curl -H "Authorization: Bearer <id-token>" -H "Content-Type: application/json" \
  -d '{"a": 10, "b": 4}' https://<api-host>/api/eks/v1/add
```

## Deploy

You need the platform deployed, the GitHub environment `dev` with the variables `AWS_REGION`, `COGNITO_USER_POOL_ID`,
`COGNITO_APP_CLIENT_ID`, `GITOPS_APP_ID`, `CONFIG_REPOSITORY` and the secrets `ROLE_ARN`, `AWS_ACCOUNT_ID`,
`SUPPORT_EMAIL`, `GITOPS_APP_PRIVATE_KEY`. Optional variables: `DATA_STORE` and `IAC_TOOL`
([details](docs/technical.md#configuration)). Then run the **Deploy DEV** workflow. **Destroy DEV** removes it.

## Layout

```
src/                         backend, rotation function
docs/                        product documentation
chart/                       Helm chart of the application
aws/templates/               CloudFormation / SAM units of the application, stacks.json
aws/parameters/              dev.json, prod.json (per-environment differences only)
aws/samconfig.toml
aws/terraform/               second deployment path for dev (on hold, never deployed)
scripts/                     deployment scripts (cfn_deploy, contract_check, gitops_values, backend_registry,
                             release_record, post_destroy_check, ...) and their tests
.github/workflows/           ci.yml, custom-rules-scan.yml, deploy-dev.yml, deploy-prod.yml, deploy.yml, destroy.yml
```

No secret, account number, ARN with an account or e-mail address is stored in this repository.

## Checks (same commands as the CI, from the repository root, on Linux)

```
bash scripts/ci_local.sh            # every job of ci.yml (iac python-core chart image terraform); tools and variables in the script header
```

Workflows are described in [technical.md](docs/technical.md#delivery). Actions are pinned by commit SHA; AWS access is OIDC only.
