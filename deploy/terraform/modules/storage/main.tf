# Tenant files: one private bucket. Keys are `tenants/<tenant id>/...`; the application builds
# them in one place (core/storage.py) and checks the tenant prefix on every call.
# The KMS key wraps each tenant's data key for its secrets (ADR 0020).
# The backup bucket joins with the milestone that uses it.

variable "name" {
  type = string
}

variable "account_id" {
  description = "Keeps the bucket name globally unique without writing the account id in the repository"
  type        = string
}

variable "upload_origin" {
  description = "The console's public origin (https://host). Browsers upload to the bucket with presigned PUTs from there"
  type        = string

  validation {
    condition     = can(regex("^https://[a-z0-9.-]+(:[0-9]+)?$", var.upload_origin))
    error_message = "upload_origin must be https://host[:port], with no path and no trailing slash."
  }
}

variable "noncurrent_days" {
  description = "How long a deleted or replaced file can still be restored"
  type        = number
  default     = 30
}

resource "aws_s3_bucket" "files" {
  #checkov:skip=CKV_AWS_18:Access logging needs a second bucket; CloudTrail data events can be enabled instead when needed
  #checkov:skip=CKV_AWS_144:Cross-region replication is out of proportion for a demo
  #checkov:skip=CKV_AWS_145:SSE-S3 is enough for files; the KMS key is for tenant secrets only (ADR 0020), and each S3 request on it would be a KMS request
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

# The browser's presigned PUT from the console, and nothing else: one origin, one method, the
# two headers the signature fixes. The same rule is set locally by `ensure-bucket`
# (core/storage.py, upload_cors_rule).
resource "aws_s3_bucket_cors_configuration" "files" {
  bucket = aws_s3_bucket.files.id
  cors_rule {
    allowed_origins = [var.upload_origin]
    allowed_methods = ["PUT"]
    allowed_headers = ["content-type", "x-amz-checksum-sha256"]
    max_age_seconds = 3000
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

# --- Tenant data keys (ADR 0020) -----------------------------------------------------------

# Wraps each tenant's data key; the application asks with an encryption context that names the
# tenant, and the node's role may use the key only that way (modules/node). Deleting the key
# would make every stored secret unreadable: it is kept, and a deletion waits 30 days.
resource "aws_kms_key" "app" {
  description             = "${var.name}: wraps tenant data keys (ADR 0020)"
  enable_key_rotation     = true
  deletion_window_in_days = 30
  policy                  = data.aws_iam_policy_document.app_key.json

  lifecycle {
    prevent_destroy = true
  }
}

resource "aws_kms_alias" "app" {
  name          = "alias/${var.name}-app"
  target_key_id = aws_kms_key.app.key_id
}

# AWS's default key policy: the account's IAM policies decide who may use the key. Without it
# nobody, the account included, could manage the key again.
data "aws_iam_policy_document" "app_key" {
  #checkov:skip=CKV_AWS_109:In a key policy the resource "*" is this key, and the principal is the account itself
  #checkov:skip=CKV_AWS_111:As above: the account's IAM policies grant the actual use
  #checkov:skip=CKV_AWS_356:As above
  statement {
    sid       = "AccountIam"
    actions   = ["kms:*"]
    resources = ["*"]
    principals {
      type        = "AWS"
      identifiers = ["arn:aws:iam::${var.account_id}:root"]
    }
  }
}

output "files_bucket" {
  value = aws_s3_bucket.files.bucket
}

output "files_bucket_arn" {
  value = aws_s3_bucket.files.arn
}

output "upload_origin" {
  description = "The one origin browsers may upload from"
  value       = var.upload_origin
}

output "kms_key_arn" {
  value = aws_kms_key.app.arn
}

output "kms_key_alias" {
  value = aws_kms_alias.app.name
}
