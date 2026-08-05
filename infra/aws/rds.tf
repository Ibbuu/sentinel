# ---------------------------------------------------------------------------
# RDS Postgres 16 for Phase 1 (design §6.1). Single-AZ db.t4g.small in the
# Phase 0 private subnets, reachable only from the EKS node security group.
# The master password is generated here and stored in Secrets Manager, never
# rendered into a variable or committed. Storage is encrypted with the same
# customer-managed KMS key EKS uses for Secret encryption.
#
# WRITTEN, NOT APPLIED in chunk 1 — the operator runs `terraform apply` before
# the chunk that first needs a live database (chunk 6 e2e).
#
# Deferred: Secrets Manager managed rotation (design §10) and the
# ExternalSecrets wiring land in chunk 6. Multi-AZ, read replicas, and
# parameter tuning are Phase 8 hardening.
# ---------------------------------------------------------------------------

variable "db_name" {
  description = "Initial database created in the RDS instance."
  type        = string
  default     = "sentinel"
}

variable "db_username" {
  description = "Master username for the RDS instance."
  type        = string
  default     = "sentinel"
}

variable "db_instance_class" {
  description = "RDS instance class. db.t4g.small is the Phase 1 baseline."
  type        = string
  default     = "db.t4g.small"
}

variable "db_allocated_storage" {
  description = "Allocated storage in GB (gp3)."
  type        = number
  default     = 20
}

resource "random_password" "rds" {
  length  = 32
  special = false
}

resource "aws_db_subnet_group" "sentinel" {
  name       = "${var.cluster_name}-rds"
  subnet_ids = module.vpc.private_subnets
}

resource "aws_security_group" "rds" {
  name        = "${var.cluster_name}-rds"
  description = "Postgres access for Sentinel — from EKS worker nodes only."
  vpc_id      = module.vpc.vpc_id
}

resource "aws_vpc_security_group_ingress_rule" "rds_from_nodes" {
  security_group_id            = aws_security_group.rds.id
  description                  = "Postgres 5432 from EKS worker nodes."
  from_port                    = 5432
  to_port                      = 5432
  ip_protocol                  = "tcp"
  referenced_security_group_id = module.eks.node_security_group_id
}

resource "aws_db_instance" "sentinel" {
  identifier     = "${var.cluster_name}-postgres"
  engine         = "postgres"
  engine_version = "16"
  instance_class = var.db_instance_class

  db_name  = var.db_name
  username = var.db_username
  password = random_password.rds.result

  allocated_storage = var.db_allocated_storage
  storage_type      = "gp3"
  storage_encrypted = true
  kms_key_id        = module.eks.kms_key_arn

  db_subnet_group_name   = aws_db_subnet_group.sentinel.name
  vpc_security_group_ids = [aws_security_group.rds.id]
  multi_az               = false
  publicly_accessible    = false

  backup_retention_period   = 7
  deletion_protection       = true
  copy_tags_to_snapshot     = true
  skip_final_snapshot       = false
  final_snapshot_identifier = "${var.cluster_name}-postgres-final"
}

resource "aws_secretsmanager_secret" "rds" {
  name        = "${var.cluster_name}/rds/credentials"
  description = "Sentinel RDS Postgres master credentials + connection info."
  kms_key_id  = module.eks.kms_key_arn
}

resource "aws_secretsmanager_secret_version" "rds" {
  secret_id = aws_secretsmanager_secret.rds.id
  secret_string = jsonencode({
    username = var.db_username
    password = random_password.rds.result
    host     = aws_db_instance.sentinel.address
    port     = aws_db_instance.sentinel.port
    dbname   = var.db_name
  })
}
