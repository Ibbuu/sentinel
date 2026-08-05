variable "aws_region" {
  description = "AWS region for the Phase 0 cluster."
  type        = string
  default     = "us-east-1"
}

variable "environment" {
  description = "Environment tag, e.g. dev, phase0."
  type        = string
  default     = "phase0"
}

variable "cluster_name" {
  description = "EKS cluster name."
  type        = string
  default     = "sentinel-phase0"
}

variable "cluster_version" {
  description = "Kubernetes version for the EKS control plane."
  type        = string
  default     = "1.31"
}

variable "vpc_cidr" {
  description = "CIDR block for the VPC."
  type        = string
  default     = "10.42.0.0/16"
}

variable "node_instance_types" {
  description = "Instance types for the default managed node group. t3.medium is cost-conscious for Phase 0; size up once Online Boutique + Chaos Mesh + the agent workload are all running together."
  type        = list(string)
  default     = ["t3.medium"]
}

variable "node_desired_size" {
  type    = number
  default = 2
}

variable "node_min_size" {
  type    = number
  default = 1
}

variable "node_max_size" {
  type    = number
  default = 4
}

variable "admin_cidr_blocks" {
  description = <<-EOT
    CIDR blocks allowed to reach the EKS public API endpoint (your IP, your
    office/VPN range, your CI runner's egress range). There is no default on
    purpose: leaving this open to 0.0.0.0/0 is a demo shortcut, not a
    production one, and this variable forces a conscious choice instead.
    Find your own IP with: curl -s https://checkip.amazonaws.com
  EOT
  type        = list(string)

  validation {
    condition     = length(var.admin_cidr_blocks) > 0 && !contains(var.admin_cidr_blocks, "0.0.0.0/0")
    error_message = "Set at least one specific CIDR (e.g. [\"203.0.113.4/32\"]). 0.0.0.0/0 is not allowed here."
  }
}

variable "caller_access_principal_arn" {
  description = <<-EOT
    IAM principal ARN (user or role) that should get EKS cluster-admin access
    via an EKS access entry. Defaults to whatever `aws sts get-caller-identity`
    resolves to at apply time if left null.
  EOT
  type        = string
  default     = null
}
