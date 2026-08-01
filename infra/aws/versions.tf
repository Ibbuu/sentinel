terraform {
  required_version = ">= 1.9"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
  }

  # Uncomment once you've created an S3 bucket + DynamoDB lock table for
  # remote state. Local state is fine for Phase 0, not for anything after.
  # backend "s3" {
  #   bucket         = "project-sentinel-tfstate-<your-account-id>"
  #   key            = "phase0/eks/terraform.tfstate"
  #   region         = "us-east-1"
  #   dynamodb_table = "project-sentinel-tf-locks"
  #   encrypt        = true
  # }
}

provider "aws" {
  region = var.aws_region

  default_tags {
    tags = {
      Project     = "project-sentinel"
      Environment = var.environment
      ManagedBy   = "terraform"
    }
  }
}
