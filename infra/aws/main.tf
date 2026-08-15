data "aws_availability_zones" "available" {
  filter {
    name   = "opt-in-status"
    values = ["opt-in-not-required"]
  }
}

data "aws_caller_identity" "current" {}

locals {
  azs = slice(data.aws_availability_zones.available.names, 0, 3)

  # Falls back to whoever is running `terraform apply` if the variable is unset.
  admin_principal_arn = coalesce(var.caller_access_principal_arn, data.aws_caller_identity.current.arn)
}

# ---------------------------------------------------------------------------
# Networking. One NAT gateway per AZ — a single shared NAT is a single point
# of failure for every private subnet in the other two AZs, which is exactly
# the kind of demo shortcut this pass is removing. Flow logs are on for the
# same reason CloudTrail-style audit logging matters everywhere else in this
# project: you want a record of what talked to what. No database subnets yet
# (those arrive with the Terraform for RDS/ElastiCache in Phase 4).
# ---------------------------------------------------------------------------
module "vpc" {
  source  = "terraform-aws-modules/vpc/aws"
  version = "~> 6.0"

  name = "${var.cluster_name}-vpc"
  cidr = var.vpc_cidr
  azs  = local.azs

  private_subnets = [for i in range(length(local.azs)) : cidrsubnet(var.vpc_cidr, 4, i)]
  public_subnets  = [for i in range(length(local.azs)) : cidrsubnet(var.vpc_cidr, 4, i + 8)]

  enable_nat_gateway     = true
  one_nat_gateway_per_az = true # was single_nat_gateway=true; that's a SPOF, not production
  enable_dns_hostnames   = true
  enable_dns_support     = true

  enable_flow_log                                 = true
  create_flow_log_cloudwatch_log_group            = true
  create_flow_log_cloudwatch_iam_role             = true
  flow_log_cloudwatch_log_group_retention_in_days = 90

  # Required tags for the EKS/ALB controllers to auto-discover subnets.
  public_subnet_tags = {
    "kubernetes.io/role/elb"                    = "1"
    "kubernetes.io/cluster/${var.cluster_name}" = "shared"
  }
  private_subnet_tags = {
    "kubernetes.io/role/internal-elb"           = "1"
    "kubernetes.io/cluster/${var.cluster_name}" = "shared"
  }
}

# ---------------------------------------------------------------------------
# EKS cluster. Uses the v21 module's access-entry API (authentication_mode =
# API) rather than the legacy aws-auth ConfigMap.
# ---------------------------------------------------------------------------
module "eks" {
  source  = "terraform-aws-modules/eks/aws"
  version = "~> 21.0"

  name               = var.cluster_name
  kubernetes_version = var.cluster_version

  vpc_id     = module.vpc.vpc_id
  subnet_ids = module.vpc.private_subnets

  # Private access is always on so anything inside the VPC (a future CI
  # runner, a bastion) can reach the API without traversing the internet.
  # Public access stays restricted to admin_cidr_blocks — never 0.0.0.0/0,
  # enforced by that variable's validation block.
  endpoint_private_access      = true
  endpoint_public_access       = true
  endpoint_public_access_cidrs = var.admin_cidr_blocks

  # Control-plane audit logging to CloudWatch. This is the EKS half of the
  # audit trail the brief asks for; CloudTrail covers the AWS-API half.
  enabled_log_types = ["api", "audit", "authenticator", "controllerManager", "scheduler"]

  authentication_mode = "API"
  access_entries = {
    admin = {
      principal_arn = local.admin_principal_arn
      policy_associations = {
        admin = {
          policy_arn = "arn:aws:eks::aws:cluster-access-policy/AmazonEKSClusterAdminPolicy"
          access_scope = {
            type = "cluster"
          }
        }
      }
    }
  }

  eks_managed_node_groups = {
    default = {
      instance_types = var.node_instance_types
      min_size       = var.node_min_size
      max_size       = var.node_max_size
      desired_size   = var.node_desired_size

      # IMDSv2 only (blocks the classic SSRF-to-credential-theft path) and
      # encrypted root volumes — both off by default upstream, both
      # non-negotiable for anything real.
      metadata_options = {
        http_tokens                 = "required"
        http_put_response_hop_limit = 1
      }
      block_device_mappings = {
        xvda = {
          device_name = "/dev/xvda"
          ebs = {
            volume_size = 50
            volume_type = "gp3"
            encrypted   = true
          }
        }
      }
    }
  }

  # Encrypts Kubernetes Secret objects at rest with a customer-managed KMS
  # key, on top of the EBS/etcd encryption AWS already does by default.
  encryption_config = {
    resources = ["secrets"]
  }

  addons = {
    # vpc-cni + kube-proxy must install BEFORE the node group, or nodes never
    # get a CNI and stay NotReady (the node group then fails). coredns is a
    # Deployment that needs a Ready node, so it stays after compute.
    coredns    = {}
    kube-proxy = { before_compute = true }
    # enableNetworkPolicy makes the CNI actually enforce our NetworkPolicies —
    # without it the default-deny manifests in k8s/security/ are inert.
    vpc-cni = {
      before_compute       = true
      configuration_values = jsonencode({ enableNetworkPolicy = "true" })
    }
    eks-pod-identity-agent = { before_compute = true }
  }
}
