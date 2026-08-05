# ---------------------------------------------------------------------------
# S3 bucket for Phase 1 (design §4.7, §7): plain-text RCA documents written by
# the RCA sink, and manual-report attachments uploaded via presigned URLs.
# Private, versioned, KMS-encrypted with the same EKS customer-managed key.
#
# WRITTEN, NOT APPLIED in chunk 1 — applied by the operator alongside RDS.
# ---------------------------------------------------------------------------

resource "aws_s3_bucket" "sentinel" {
  bucket = "project-sentinel-${data.aws_caller_identity.current.account_id}-${var.environment}"
}

resource "aws_s3_bucket_public_access_block" "sentinel" {
  bucket                  = aws_s3_bucket.sentinel.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_ownership_controls" "sentinel" {
  bucket = aws_s3_bucket.sentinel.id
  rule {
    object_ownership = "BucketOwnerEnforced"
  }
}

resource "aws_s3_bucket_versioning" "sentinel" {
  bucket = aws_s3_bucket.sentinel.id
  versioning_configuration {
    status = "Enabled"
  }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "sentinel" {
  bucket = aws_s3_bucket.sentinel.id
  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm     = "aws:kms"
      kms_master_key_id = module.eks.kms_key_arn
    }
    bucket_key_enabled = true
  }
}
