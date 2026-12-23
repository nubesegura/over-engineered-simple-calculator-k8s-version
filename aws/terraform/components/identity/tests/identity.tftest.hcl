# Offline: the AWS provider is mocked, nothing is created.
mock_provider "aws" {
  mock_data "aws_region" {
    defaults = { region = "us-east-2" }
  }
  mock_data "aws_partition" {
    defaults = { partition = "aws", dns_suffix = "amazonaws.com" }
  }
  mock_data "aws_caller_identity" {
    defaults = { account_id = "111122223333" }
  }
  mock_resource "aws_iam_role" {
    defaults = { arn = "arn:aws:iam::111122223333:role/iamr-mock" }
  }
}

override_data {
  target = data.aws_ssm_parameter.cluster_name
  values = { insecure_value = "eks-mock" }
}

override_data {
  target = data.aws_ssm_parameter.namespace
  values = { insecure_value = "calculator" }
}

variables {
  context                   = "oecalc"
  region_code               = "useast2"
  env_type                  = "dev"
  cluster_name_parameter    = "/platform/dev/cluster/name"
  namespace_parameter       = "/platform/dev/apps/calculator/namespace"
  permissions_boundary_name = "iamp-useast2-baseline-boundary-org"
  kms_key_arn               = "arn:aws:kms:us-east-2:111122223333:key/00000000-0000-0000-0000-000000000000"
  key_alias                 = "alias/kms-mock"
  alerts_topic_arn          = "arn:aws:sns:us-east-2:111122223333:sns-mock"
  app_secret_arn            = "arn:aws:secretsmanager:us-east-2:111122223333:secret:sm-mock-AbC123"
  cursor_secret_arn         = "arn:aws:secretsmanager:us-east-2:111122223333:secret:sm-cur-AbC123"
  master_secret_arn         = "arn:aws:secretsmanager:us-east-2:111122223333:secret:sm-adm-AbC123"
}

run "three_roles" {
  command = apply

  assert {
    condition = alltrue([
      for name, role in module.workload : (
        role.effective_settings.role_name == "iamr-useast2-oecalc-eks-${name}-dev" &&
        role.effective_settings.service_account == name && role.effective_settings.namespace == "calculator" &&
        role.effective_settings.cluster_name == "eks-mock" &&
        role.effective_settings.role_boundary == "arn:aws:iam::111122223333:policy/iamp-useast2-baseline-boundary-org"
      )
    ]) && join(",", keys(module.workload)) == "calc,history,migrate"
    error_message = "Role names, service accounts and boundary must equal identity.yaml."
  }

  assert {
    condition = alltrue([
      for name, role in module.workload : jsonencode(role.effective_settings.trust_document.Statement) == jsonencode([{
        Effect    = "Allow"
        Principal = { Service = "pods.eks.amazonaws.com" }
        Action    = ["sts:AssumeRole", "sts:TagSession"]
        Condition = { StringEquals = {
          "aws:SourceAccount"                         = "111122223333"
          "aws:RequestTag/kubernetes-namespace"       = "calculator"
          "aws:RequestTag/kubernetes-service-account" = name
          "aws:RequestTag/eks-cluster-name"           = "eks-mock"
        } }
      }])
    ])
    error_message = "Each trust policy names its account, cluster, namespace and service account."
  }

  assert {
    condition = join(";", [for name, role in module.workload : "${name}=${join(",", role.effective_settings.policy_document.Statement[*].Sid)}"]) == join(";", [
      "calc=ReadTheApplicationSecret,DecryptTheSecretThroughSecretsManager,PublishToTheAlertsTopic,UseTheDataKeyThroughSns",
      "history=ReadTheApplicationSecret,ReadTheCursorSecret,DecryptTheSecretThroughSecretsManager,PublishToTheAlertsTopic,UseTheDataKeyThroughSns",
      "migrate=ReadTheMasterSecret,ReadTheApplicationSecret,DecryptTheSecretThroughSecretsManager",
    ])
    error_message = "Each role has the statements of identity.yaml and no other."
  }

  assert {
    condition = jsonencode(module.workload["migrate"].effective_settings.policy_document.Statement) == jsonencode([
      { Sid = "ReadTheMasterSecret", Effect = "Allow", Action = "secretsmanager:GetSecretValue", Resource = var.master_secret_arn },
      { Sid = "ReadTheApplicationSecret", Effect = "Allow", Action = "secretsmanager:GetSecretValue", Resource = var.app_secret_arn },
      {
        Sid = "DecryptTheSecretThroughSecretsManager", Effect = "Allow", Action = "kms:Decrypt", Resource = var.kms_key_arn
        Condition = {
          "ForAnyValue:StringEquals" = { "kms:ResourceAliases" = var.key_alias }
          StringEquals               = { "kms:ViaService" = "secretsmanager.us-east-2.amazonaws.com" }
        }
      },
    ])
    error_message = "Secrets by ARN; the key by ARN, alias and service."
  }

  assert {
    condition = (
      module.workload["history"].effective_settings.policy_document.Statement[1].Resource == var.cursor_secret_arn &&
      jsonencode(module.workload["calc"].effective_settings.policy_document.Statement[3].Action) == jsonencode(["kms:GenerateDataKey", "kms:Decrypt"]) &&
      module.workload["calc"].effective_settings.policy_document.Statement[3].Condition.StringEquals["kms:ViaService"] == "sns.us-east-2.amazonaws.com"
    )
    error_message = "Only history reads the cursor key; publishing uses the key through SNS."
  }
}
