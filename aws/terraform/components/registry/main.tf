# The single image repository of the application, with a repository policy that lets only the platform nodes pull.
data "aws_partition" "current" {}

data "aws_caller_identity" "current" {}

data "aws_ssm_parameter" "node_role_name" {
  name = var.node_role_name_parameter
}

locals {
  account_arn = "arn:${data.aws_partition.current.partition}:iam::${data.aws_caller_identity.current.account_id}"
}

module "repository" {
  source = "git::https://github.com/nubesegura/nubesegura-terraform-modules.git//blocks/aws/ecr-repository?ref=v1.0.0"

  context        = var.context
  region_code    = var.region_code
  env_type       = var.env_type
  descriptor     = "eks"
  kms_key_arn    = var.kms_key_arn
  images_to_keep = var.images_to_keep
  force_delete   = var.force_delete
}

# The node role belongs to another repository and may not exist yet, so it is named in a condition on the caller
# instead of as a principal, which ECR would reject. Pushes come from the pipeline role through its own IAM policy.
resource "aws_ecr_repository_policy" "this" {
  repository = module.repository.repository_name

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Sid       = "PullByThePlatformNodesOnly"
      Effect    = "Allow"
      Principal = { AWS = "${local.account_arn}:root" }
      Action = [
        "ecr:BatchCheckLayerAvailability",
        "ecr:BatchGetImage",
        "ecr:GetDownloadUrlForLayer",
      ]
      Condition = {
        ArnEquals = { "aws:PrincipalArn" = ["${local.account_arn}:role/${data.aws_ssm_parameter.node_role_name.insecure_value}"] }
      }
    }]
  })
}
