output "cluster_name" {
  value = module.eks.cluster_name
}

output "cluster_endpoint" {
  value = module.eks.cluster_endpoint
}

output "vpc_id" {
  value = module.vpc.vpc_id
}

output "configure_kubectl" {
  description = "Run this to point kubectl at the new cluster."
  value       = "aws eks update-kubeconfig --region ${var.aws_region} --name ${module.eks.cluster_name}"
}

# --- Phase 1 data layer (rds.tf, s3.tf) ------------------------------------

output "rds_endpoint" {
  description = "RDS Postgres connection endpoint (host:port)."
  value       = aws_db_instance.sentinel.endpoint
}

output "rds_secret_arn" {
  description = "Secrets Manager ARN holding the RDS master credentials + connection info."
  value       = aws_secretsmanager_secret.rds.arn
}

output "rca_bucket_name" {
  description = "S3 bucket for RCA documents and manual-report attachments."
  value       = aws_s3_bucket.sentinel.id
}
