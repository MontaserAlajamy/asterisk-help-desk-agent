terraform {
  # 1.11+: write-only arguments (value_wo) and ephemeral resources keep generated secrets out of the state.
  required_version = ">= 1.11"
  required_providers {
    aws     = { source = "hashicorp/aws", version = "~> 6.74" }
    random  = { source = "hashicorp/random", version = "~> 3.9" }
    archive = { source = "hashicorp/archive", version = "~> 2.8" }
  }

  # Remote state in the artifacts bucket this stack creates (output artifacts_bucket). Bootstrap once:
  #   1. terraform apply with local state (this block commented out) so the bucket exists;
  #   2. uncomment the block, then
  #      terraform init -migrate-state -backend-config="bucket=$(terraform output -raw artifacts_bucket)" \
  #        -backend-config="region=eu-north-1"
  #   3. delete the local terraform.tfstate* files once `terraform plan` shows no changes.
  # backend "s3" {
  #   key          = "state/terraform.tfstate"
  #   use_lockfile = true # S3 native locking, no DynamoDB table
  #   encrypt      = true
  # }
}

provider "aws" {
  region = var.region
  default_tags { tags = { Project = var.project, ManagedBy = "terraform" } }
}
