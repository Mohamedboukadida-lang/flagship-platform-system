# Tenant files: one private bucket. Keys are `tenants/<tenant id>/...`; the application builds
# them in one place (core/storage.py) and checks the tenant prefix on every call.
# The backup bucket and the KMS key join with the milestones that use them.

variable "name" {
  type = string
}

variable "account_id" {
  description = "Keeps the bucket name globally unique without writing the account id in the repository"
  type        = string
}

variable "noncurrent_days" {
  description = "How long a deleted or replaced file can still be restored"
  type        = number
  default     = 30
}

resource "aws_s3_bucket" "files" {
  #checkov:skip=CKV_AWS_18:Access logging needs a second bucket; CloudTrail data events can be enabled instead when needed
  #checkov:skip=CKV_AWS_144:Cross-region replication is out of proportion for a demo
  #checkov:skip=CKV_AWS_145:SSE-S3 for now; the KMS key arrives with data-source secrets (M5), see ADR 0008
  #checkov:skip=CKV2_AWS_62:Nothing consumes bucket events yet
  bucket = "${var.name}-files-${var.account_id}"

  lifecycle {
    prevent_destroy = true
  }
}

# No ACLs at all: the bucket owner owns every object, access is decided by IAM alone.
resource "aws_s3_bucket_ownership_controls" "files" {
  bucket = aws_s3_bucket.files.id
  rule {
    object_ownership = "BucketOwnerEnforced"
  }
}

resource "aws_s3_bucket_public_access_block" "files" {
  bucket                  = aws_s3_bucket.files.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

# Versioning keeps an overwritten or deleted file restorable for `noncurrent_days`.
resource "aws_s3_bucket_versioning" "files" {
  bucket = aws_s3_bucket.files.id
  versioning_configuration {
    status = "Enabled"
  }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "files" {
  bucket = aws_s3_bucket.files.id
  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

resource "aws_s3_bucket_lifecycle_configuration" "files" {
  bucket = aws_s3_bucket.files.id
  rule {
    id     = "expire-old-versions"
    status = "Enabled"
    filter {}
    noncurrent_version_expiration {
      noncurrent_days = var.noncurrent_days
    }
    # A presigned upload that was never finished.
    abort_incomplete_multipart_upload {
      days_after_initiation = 1
    }
  }
  rule {
    id     = "remove-expired-delete-markers"
    status = "Enabled"
    filter {}
    expiration {
      expired_object_delete_marker = true
    }
  }
}

data "aws_iam_policy_document" "tls_only" {
  statement {
    sid       = "DenyInsecureTransport"
    effect    = "Deny"
    actions   = ["s3:*"]
    resources = [aws_s3_bucket.files.arn, "${aws_s3_bucket.files.arn}/*"]
    principals {
      type        = "*"
      identifiers = ["*"]
    }
    condition {
      test     = "Bool"
      variable = "aws:SecureTransport"
      values   = ["false"]
    }
  }
}

resource "aws_s3_bucket_policy" "files" {
  bucket = aws_s3_bucket.files.id
  policy = data.aws_iam_policy_document.tls_only.json

  # Both change the bucket's access settings; S3 can refuse the second while the first is applied.
  depends_on = [aws_s3_bucket_public_access_block.files]
}

output "files_bucket" {
  value = aws_s3_bucket.files.bucket
}

output "files_bucket_arn" {
  value = aws_s3_bucket.files.arn
}
