# Offline: the AWS provider is mocked, nothing is created.
mock_provider "aws" {
  mock_data "aws_partition" {
    defaults = { partition = "aws", dns_suffix = "amazonaws.com" }
  }
  mock_data "aws_caller_identity" {
    defaults = { account_id = "111122223333" }
  }
  mock_data "aws_ssm_parameter" {
    defaults = { insecure_value = "iamr-mock-node" }
  }
}

variables {
  context                  = "oecalc"
  region_code              = "useast2"
  env_type                 = "dev"
  node_role_name_parameter = "/platform/dev/cluster/node-role-name"
  kms_key_arn              = "arn:aws:kms:us-east-2:111122223333:key/00000000-0000-0000-0000-000000000000"
  images_to_keep           = 10
  force_delete             = true
}

run "repository_pulled_by_the_nodes_only" {
  command = apply

  assert {
    condition     = output.repository_name == "ecr-useast2-oecalc-eks-dev" && aws_ecr_repository_policy.this.repository == output.repository_name
    error_message = "Repository name must equal registry.yaml."
  }

  assert {
    condition = jsonencode(jsondecode(aws_ecr_repository_policy.this.policy).Statement) == jsonencode([{
      Sid       = "PullByThePlatformNodesOnly"
      Effect    = "Allow"
      Principal = { AWS = "arn:aws:iam::111122223333:root" }
      Action    = ["ecr:BatchCheckLayerAvailability", "ecr:BatchGetImage", "ecr:GetDownloadUrlForLayer"]
      Condition = { ArnEquals = { "aws:PrincipalArn" = ["arn:aws:iam::111122223333:role/iamr-mock-node"] } }
    }])
    error_message = "Pull only, by the node role only, as in registry.yaml."
  }
}
