# Offline check: every provider call is mocked, so this needs no AWS account and creates
# nothing. It catches expression and wiring errors that `terraform validate` cannot see.
#   terraform -chdir=deploy/terraform/envs/demo test

mock_provider "aws" {
  mock_data "aws_caller_identity" {
    defaults = { account_id = "000000000000" }
  }
  mock_data "aws_ssm_parameter" {
    defaults = { insecure_value = "ami-00000000000000000" }
  }
  mock_data "aws_iam_policy_document" {
    defaults = { json = "{\"Version\":\"2012-10-17\",\"Statement\":[]}" }
  }
  mock_resource "aws_eip" {
    defaults = { public_ip = "203.0.113.10" }
  }
  mock_resource "aws_ecr_repository" {
    defaults = { repository_url = "registry.example.test/repository" }
  }
}

variables {
  github_repo = "example-owner/example-repo"
  alert_email = "alerts@example.org"
}

run "defaults" {
  command = apply

  assert {
    condition     = output.demo_host == "203-0-113-10.sslip.io"
    error_message = "Without a domain the host must be derived from the Elastic IP."
  }
  assert {
    condition     = length(aws_route53_record.demo) == 0
    error_message = "No DNS record without a zone and a domain."
  }
  assert {
    condition     = output.release_document == "lotse-demo-release"
    error_message = "The release document name is part of the deploy contract."
  }
  assert {
    condition     = output.files_bucket == "lotse-demo-files-000000000000"
    error_message = "The files bucket name must hold the account id (the release passes it to the chart)."
  }
  assert {
    condition     = !startswith(var.instance_type, "t")
    error_message = "Inference holds the CPUs for seconds; a burstable instance runs out of credits (ADR 0015)."
  }
  assert {
    condition     = module.storage.upload_origin == "https://203-0-113-10.sslip.io"
    error_message = "Browsers upload from the demo's own https origin."
  }
  assert {
    condition     = var.root_volume_gb >= 50
    error_message = "The node needs room for the images and about 7 GB of models (ADR 0015)."
  }
}

run "own_domain" {
  command = apply

  variables {
    domain_name     = "demo.example.org"
    route53_zone_id = "Z0000000000000"
  }

  assert {
    condition     = output.demo_host == "demo.example.org"
    error_message = "A configured domain must be used as the host."
  }
  assert {
    condition     = length(aws_route53_record.demo) == 1
    error_message = "A zone and a domain must produce one A record."
  }
  assert {
    condition     = module.storage.upload_origin == "https://demo.example.org"
    error_message = "With its own domain, uploads are allowed from that domain."
  }
}

run "existing_oidc_provider_is_reused" {
  command = apply

  variables {
    existing_github_oidc_provider_arn = "arn:aws:iam::000000000000:oidc-provider/token.actions.githubusercontent.com"
  }

  assert {
    condition     = module.github_oidc.oidc_provider_arn == var.existing_github_oidc_provider_arn
    error_message = "An existing provider must be reused, not created a second time."
  }
}

run "files_bucket_is_private_versioned_and_encrypted" {
  command = apply

  module {
    source = "../../modules/storage"
  }

  variables {
    name          = "lotse-demo"
    account_id    = "000000000000"
    upload_origin = "https://demo.example.org"
  }

  assert {
    condition = (
      length(aws_s3_bucket_cors_configuration.files.cors_rule) == 1 &&
      one(aws_s3_bucket_cors_configuration.files.cors_rule).allowed_origins == toset(["https://demo.example.org"]) &&
      one(aws_s3_bucket_cors_configuration.files.cors_rule).allowed_methods == toset(["PUT"]) &&
      one(aws_s3_bucket_cors_configuration.files.cors_rule).allowed_headers == toset(["content-type", "x-amz-checksum-sha256"])
    )
    error_message = "Browsers may only PUT, from the console's origin, with the two signed headers."
  }

  assert {
    condition = alltrue([
      aws_s3_bucket_public_access_block.files.block_public_acls,
      aws_s3_bucket_public_access_block.files.block_public_policy,
      aws_s3_bucket_public_access_block.files.ignore_public_acls,
      aws_s3_bucket_public_access_block.files.restrict_public_buckets,
    ])
    error_message = "Every public access block setting must be on."
  }
  assert {
    condition     = one(aws_s3_bucket_ownership_controls.files.rule).object_ownership == "BucketOwnerEnforced"
    error_message = "ACLs must be disabled."
  }
  assert {
    condition     = one(aws_s3_bucket_versioning.files.versioning_configuration).status == "Enabled"
    error_message = "Versioning keeps deleted files restorable."
  }
  assert {
    condition     = one(one(aws_s3_bucket_server_side_encryption_configuration.files.rule).apply_server_side_encryption_by_default).sse_algorithm == "AES256"
    error_message = "Files must be encrypted at rest."
  }
  assert {
    condition     = aws_s3_bucket_lifecycle_configuration.files.rule[0].noncurrent_version_expiration[0].noncurrent_days == 30
    error_message = "Old versions expire after 30 days by default."
  }
  assert {
    condition     = toset(one(data.aws_iam_policy_document.tls_only.statement[0].condition).values) == toset(["false"])
    error_message = "The bucket policy must refuse requests without TLS."
  }
  assert {
    condition     = aws_kms_key.app.enable_key_rotation && aws_kms_key.app.deletion_window_in_days == 30
    error_message = "The tenant data-key key rotates, and a deletion waits 30 days (ADR 0020)."
  }
  assert {
    condition     = aws_kms_alias.app.name == "alias/lotse-demo-app"
    error_message = "The key's alias names the deployment."
  }
  assert {
    condition = (
      length(data.aws_iam_policy_document.app_key.statement) == 1 &&
      toset(flatten([for p in data.aws_iam_policy_document.app_key.statement[0].principals : p.identifiers])) == toset(["arn:aws:iam::000000000000:root"])
    )
    error_message = "The key policy hands the key to the account's IAM and to nobody else."
  }
}

run "node_gives_pods_the_files_bucket_and_nothing_wider" {
  command = apply

  module {
    source = "../../modules/node"
  }

  variables {
    name                = "lotse-demo"
    region              = "eu-central-1"
    subnet_id           = "subnet-00000000"
    security_group_id   = "sg-00000000"
    instance_type       = "m7i.xlarge"
    root_volume_gb      = 50
    domain_name         = ""
    k3s_channel         = "stable"
    registry            = "000000000000.dkr.ecr.eu-central-1.amazonaws.com"
    ecr_repository_arns = ["arn:aws:ecr:eu-central-1:000000000000:repository/lotse-api"]
    secret_arn          = "arn:aws:secretsmanager:eu-central-1:000000000000:secret:lotse-demo-app"
    secret_name         = "lotse-demo-app"
    files_bucket        = "lotse-demo-files-000000000000"
    files_bucket_arn    = "arn:aws:s3:::lotse-demo-files-000000000000"
    kms_key_arn         = "arn:aws:kms:eu-central-1:000000000000:key/00000000-0000-0000-0000-000000000000"
  }

  assert {
    condition     = aws_instance.node.instance_type == "m7i.xlarge" && aws_instance.node.root_block_device[0].volume_size == 50
    error_message = "The node takes its size and its disk from the variables."
  }
  assert {
    condition     = aws_instance.node.metadata_options[0].http_put_response_hop_limit == 2
    error_message = "Pods are one hop away: the API and worker reach the instance role only with a hop limit of 2."
  }
  assert {
    condition     = aws_instance.node.metadata_options[0].http_tokens == "required"
    error_message = "IMDSv2 only."
  }
  assert {
    condition = alltrue([
      for repo in ["lotse-api", "lotse-console"] :
      strcontains(aws_ssm_document.release.content, "${var.registry}/${repo}")
    ])
    error_message = "The release sets the API and console images from the registry the deploy workflow pushes to."
  }
  assert {
    condition = toset(flatten([
      for s in data.aws_iam_policy_document.node.statement : s.resources if s.sid == "TenantFiles"
    ])) == toset(["arn:aws:s3:::lotse-demo-files-000000000000/tenants/*"])
    error_message = "Object access must stay under tenants/ in the files bucket."
  }
  assert {
    condition = length([
      for s in data.aws_iam_policy_document.node.statement : s
      if anytrue([for a in s.actions : startswith(a, "s3:")]) && !contains(["TenantFiles", "TenantFilesList"], s.sid)
    ]) == 0
    error_message = "No other statement may grant S3 actions."
  }
  assert {
    condition = alltrue([
      for s in data.aws_iam_policy_document.node.statement : (
        toset(s.actions) == toset(["kms:GenerateDataKey", "kms:Decrypt"]) &&
        toset(s.resources) == toset([var.kms_key_arn]) &&
        toset([for c in s.condition : "${c.test} ${c.variable} ${join(",", sort(c.values))}"]) == toset([
          "StringEquals kms:EncryptionContext:purpose data-key",
          "Null kms:EncryptionContext:tenant_id false",
          "ForAllValues:StringEquals kms:EncryptionContextKeys purpose,tenant_id",
        ])
      ) if s.sid == "TenantDataKeys"
    ]) && length([for s in data.aws_iam_policy_document.node.statement : s if s.sid == "TenantDataKeys"]) == 1
    error_message = "Data keys: GenerateDataKey and Decrypt on the one key, only with a tenant and the data-key purpose (ADR 0020)."
  }
  assert {
    condition = length([
      for s in data.aws_iam_policy_document.node.statement : s
      if anytrue([for a in s.actions : startswith(a, "kms:")]) && s.sid != "TenantDataKeys"
    ]) == 0
    error_message = "No other statement may grant KMS actions."
  }
}

run "upload_origin_must_be_one_https_origin" {
  command = plan

  module {
    source = "../../modules/storage"
  }

  variables {
    name          = "lotse-demo"
    account_id    = "000000000000"
    upload_origin = "https://*"
  }

  expect_failures = [var.upload_origin]
}
