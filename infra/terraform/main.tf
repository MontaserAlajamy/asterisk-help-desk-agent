# The AI support line on AWS (phase 1: foundation).
# One small EC2 server runs the phone side and the agent (Asterisk + voice gateway with the agent + Postgres, in
# Docker). Around it: S3 for recordings, SSM Parameter Store for keys, CloudWatch for logs, alarms and auto-stop,
# a Lambda that starts the server on demand, and a monthly budget alert.
# Basic (5-minute) EC2 monitoring only: detailed monitoring costs extra and the auto-stop uses its own metric.

data "aws_caller_identity" "me" {}

data "aws_ssm_parameter" "ubuntu" {
  name = "/aws/service/canonical/ubuntu/server/24.04/stable/current/amd64/hvm/ebs-gp3/ami-id"
}

data "aws_vpc" "default" {
  default = true
}

data "aws_subnets" "default" {
  filter {
    name   = "vpc-id"
    values = [data.aws_vpc.default.id]
  }
  filter {
    name   = "default-for-az"
    values = ["true"]
  }
}

locals {
  name       = var.project
  ssm_prefix = "/${var.project}"
  ssm_arn    = "arn:aws:ssm:${var.region}:${data.aws_caller_identity.me.account_id}:parameter${local.ssm_prefix}"

  # secrets generated here (write-only); start-token is read by the Lambda only, never by the server
  generated_secrets = toset(["sip-pass-1001", "sip-pass-2001", "sip-pass-webrtc", "postgres-password", "start-token"])
  api_keys          = toset(["openrouter-api-key", "elevenlabs-api-key"])

  # what deploy.sh reads on the server
  server_parameters = ["openrouter-api-key", "elevenlabs-api-key", "postgres-password", "sip-pass-1001", "sip-pass-2001", "sip-pass-webrtc"]
  metric_namespace  = "AiSupportLine"
}

# ---------------------------------------------------------------- network: only what a call needs
resource "aws_security_group" "line" {
  name        = "${local.name}-line"
  description = "AI support line: HTTPS page and browser phone, RTP audio, optional SIP from known addresses"
  vpc_id      = data.aws_vpc.default.id

  ingress {
    description = "HTTPS: chat page, agent API, browser phone (SIP over WSS on /ws)"
    from_port   = 443
    to_port     = 443
    protocol    = "tcp"
    cidr_blocks = ["0.0.0.0/0"]
  }
  ingress {
    description = "HTTP: certificate challenge and redirect to HTTPS"
    from_port   = 80
    to_port     = 80
    protocol    = "tcp"
    cidr_blocks = ["0.0.0.0/0"]
  }
  ingress {
    description = "Call audio (RTP)"
    from_port   = 10000
    to_port     = 10100
    protocol    = "udp"
    cidr_blocks = ["0.0.0.0/0"]
  }
  dynamic "ingress" {
    for_each = length(var.sip_allowed_cidrs) > 0 ? [1] : []
    content {
      description = "SIP from known addresses only (softphones you own, the SIP provider)"
      from_port   = 5060
      to_port     = 5060
      protocol    = "udp"
      cidr_blocks = var.sip_allowed_cidrs
    }
  }
  egress {
    description = "Outbound: model and voice APIs, package installs"
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }
}

# ---------------------------------------------------------------- the server's identity: no keys on the box
data "aws_iam_policy_document" "ec2_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["ec2.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "server" {
  name               = "${local.name}-server"
  assume_role_policy = data.aws_iam_policy_document.ec2_assume.json
}

resource "aws_iam_role_policy_attachment" "ssm_core" {
  role       = aws_iam_role.server.name
  policy_arn = "arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore" # Session Manager instead of SSH
}

data "aws_iam_policy_document" "server" {
  statement {
    sid       = "WriteRecordings"
    actions   = ["s3:PutObject"]
    resources = ["${aws_s3_bucket.recordings.arn}/*"]
  }
  statement {
    sid       = "ReadCode"
    actions   = ["s3:GetObject"]
    resources = ["${aws_s3_bucket.artifacts.arn}/code/*"]
  }
  statement {
    sid       = "ReadOwnKeys"
    actions   = ["ssm:GetParameter"]
    resources = [for n in local.server_parameters : "${local.ssm_arn}/${n}"]
  }
  statement {
    sid       = "ContainerLogs" # docker awslogs driver
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.line.arn}:*"]
  }
  statement {
    sid       = "ActiveCallsMetric"
    actions   = ["cloudwatch:PutMetricData"]
    resources = ["*"] # PutMetricData has no resource ARN; limited by namespace
    condition {
      test     = "StringEquals"
      variable = "cloudwatch:namespace"
      values   = [local.metric_namespace]
    }
  }
}

resource "aws_iam_role_policy" "server" {
  name   = "${local.name}-server"
  role   = aws_iam_role.server.id
  policy = data.aws_iam_policy_document.server.json
}

resource "aws_iam_instance_profile" "server" {
  name = "${local.name}-server"
  role = aws_iam_role.server.name
}

# ---------------------------------------------------------------- the server
resource "aws_instance" "line" {
  ami                    = data.aws_ssm_parameter.ubuntu.value
  instance_type          = var.instance_type
  subnet_id              = data.aws_subnets.default.ids[0]
  vpc_security_group_ids = [aws_security_group.line.id]
  iam_instance_profile   = aws_iam_instance_profile.server.name
  user_data              = file("${path.module}/user_data.sh")
  monitoring             = false # detailed monitoring costs extra

  metadata_options {
    http_tokens                 = "required" # IMDSv2 only
    http_endpoint               = "enabled"
    http_put_response_hop_limit = 1 # bridged containers cannot reach IMDS; host-network ones are blocked by iptables
  }
  root_block_device {
    volume_size = var.root_volume_gb
    volume_type = "gp3"
    encrypted   = true
  }
  tags = { Name = local.name }

  # A newer Ubuntu image or an edited user_data.sh must not replace a running server. To rebuild it on purpose:
  #   terraform apply -replace=aws_instance.line
  lifecycle {
    ignore_changes = [ami, user_data]
  }
}

resource "aws_eip" "line" {
  instance = aws_instance.line.id
  domain   = "vpc"
  tags     = { Name = local.name }
  lifecycle {
    prevent_destroy = true # the DNS record points here
  }
}

# ---------------------------------------------------------------- recordings and transcripts
resource "aws_s3_bucket" "recordings" {
  bucket_prefix = "${local.name}-recordings-"
  force_destroy = false
  lifecycle {
    prevent_destroy = true
  }
}

resource "aws_s3_bucket_public_access_block" "recordings" {
  bucket                  = aws_s3_bucket.recordings.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_server_side_encryption_configuration" "recordings" {
  bucket = aws_s3_bucket.recordings.id
  rule {
    apply_server_side_encryption_by_default { sse_algorithm = "AES256" }
  }
}

resource "aws_s3_bucket_lifecycle_configuration" "recordings" {
  bucket = aws_s3_bucket.recordings.id
  rule {
    id     = "delete-old-calls"
    status = "Enabled"
    filter {}
    expiration { days = var.recordings_days }
    abort_incomplete_multipart_upload { days_after_initiation = 1 }
  }
}

data "aws_iam_policy_document" "recordings_tls" {
  statement {
    sid       = "TLSOnly"
    effect    = "Deny"
    actions   = ["s3:*"]
    resources = [aws_s3_bucket.recordings.arn, "${aws_s3_bucket.recordings.arn}/*"]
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

resource "aws_s3_bucket_policy" "recordings" {
  bucket     = aws_s3_bucket.recordings.id
  policy     = data.aws_iam_policy_document.recordings_tls.json
  depends_on = [aws_s3_bucket_public_access_block.recordings]
}

# ---------------------------------------------------------------- artifacts: code tarballs and the Terraform state
resource "random_id" "artifacts" {
  byte_length = 4
}

resource "aws_s3_bucket" "artifacts" {
  bucket        = "${local.name}-artifacts-${random_id.artifacts.hex}"
  force_destroy = false
  lifecycle {
    prevent_destroy = true # holds the Terraform state
  }
}

resource "aws_s3_bucket_versioning" "artifacts" {
  bucket = aws_s3_bucket.artifacts.id
  versioning_configuration { status = "Enabled" }
}

resource "aws_s3_bucket_public_access_block" "artifacts" {
  bucket                  = aws_s3_bucket.artifacts.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_ownership_controls" "artifacts" {
  bucket = aws_s3_bucket.artifacts.id
  rule { object_ownership = "BucketOwnerEnforced" }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "artifacts" {
  bucket = aws_s3_bucket.artifacts.id
  rule {
    apply_server_side_encryption_by_default { sse_algorithm = "AES256" }
  }
}

resource "aws_s3_bucket_lifecycle_configuration" "artifacts" {
  bucket     = aws_s3_bucket.artifacts.id
  depends_on = [aws_s3_bucket_versioning.artifacts]
  rule {
    id     = "expire-code"
    status = "Enabled"
    filter { prefix = "code/" }
    expiration { days = 1 }
    noncurrent_version_expiration { noncurrent_days = 1 }
  }
  rule {
    id     = "old-state-versions"
    status = "Enabled"
    filter { prefix = "state/" }
    noncurrent_version_expiration { noncurrent_days = 90 }
  }
  rule {
    id     = "abort-uploads"
    status = "Enabled"
    filter {}
    abort_incomplete_multipart_upload { days_after_initiation = 1 }
  }
}

data "aws_iam_policy_document" "artifacts_tls" {
  statement {
    sid       = "TLSOnly"
    effect    = "Deny"
    actions   = ["s3:*"]
    resources = [aws_s3_bucket.artifacts.arn, "${aws_s3_bucket.artifacts.arn}/*"]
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

resource "aws_s3_bucket_policy" "artifacts" {
  bucket     = aws_s3_bucket.artifacts.id
  policy     = data.aws_iam_policy_document.artifacts_tls.json
  depends_on = [aws_s3_bucket_public_access_block.artifacts]
}

# ---------------------------------------------------------------- keys: SSM Parameter Store (SecureString)
# Write-only values (value_wo): Terraform sends them to SSM but never stores them in the state or the plan.
# API keys are created with the placeholder "set-me" and set outside Terraform (aws ssm put-parameter --overwrite);
# deploy.sh refuses to start while one is still the placeholder. SIP passwords, the database password and the
# start-link token are generated by an ephemeral random_password; bump var.secrets_version to rotate them.
resource "aws_ssm_parameter" "api_key" {
  for_each         = local.api_keys
  name             = "${local.ssm_prefix}/${each.key}"
  type             = "SecureString"
  value_wo         = "set-me"
  value_wo_version = 1 # never bump: it would overwrite the real key with the placeholder
}

ephemeral "random_password" "generated" {
  for_each = local.generated_secrets
  length   = 32
  special  = false
}

resource "aws_ssm_parameter" "generated" {
  for_each         = local.generated_secrets
  name             = "${local.ssm_prefix}/${each.key}"
  type             = "SecureString"
  value_wo         = ephemeral.random_password.generated[each.key].result
  value_wo_version = var.secrets_version
}

# ---------------------------------------------------------------- logs, alarms, auto-stop
resource "aws_cloudwatch_log_group" "line" {
  name              = "/${local.name}"
  retention_in_days = 14
}

# The server publishes AiSupportLine/ActiveCalls every minute (deploy.sh installs the timer). No call for
# auto_stop_idle_minutes: stop. Missing data (server stopped, timer not installed yet) changes nothing; the start
# Lambda resets this alarm to OK so a restarted server is stopped again once it is idle.
resource "aws_cloudwatch_metric_alarm" "auto_stop" {
  alarm_name          = "${local.name}-idle-stop"
  alarm_description   = "Nobody is calling: stop the server to save money (start it again with the start link)."
  namespace           = local.metric_namespace
  metric_name         = "ActiveCalls"
  dimensions          = { InstanceId = aws_instance.line.id }
  statistic           = "Maximum"
  period              = 300
  evaluation_periods  = var.auto_stop_idle_minutes / 5
  threshold           = 1
  comparison_operator = "LessThanThreshold"
  treat_missing_data  = "missing"
  alarm_actions       = ["arn:aws:automate:${var.region}:ec2:stop"]
}

resource "aws_cloudwatch_metric_alarm" "status" {
  alarm_name          = "${local.name}-status-check"
  alarm_description   = "The server failed its system status check: recover it on healthy hardware."
  namespace           = "AWS/EC2"
  metric_name         = "StatusCheckFailed_System"
  dimensions          = { InstanceId = aws_instance.line.id }
  statistic           = "Maximum"
  period              = 60
  evaluation_periods  = 2
  threshold           = 1
  comparison_operator = "GreaterThanOrEqualToThreshold"
  alarm_actions       = ["arn:aws:automate:${var.region}:ec2:recover"]
}

# ---------------------------------------------------------------- start on demand: a Lambda behind a private link
data "archive_file" "power" {
  type        = "zip"
  source_file = "${path.module}/lambda/power.py"
  output_path = "${path.module}/.build/power.zip"
}

data "aws_iam_policy_document" "lambda_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["lambda.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "power" {
  name               = "${local.name}-power"
  assume_role_policy = data.aws_iam_policy_document.lambda_assume.json
}

data "aws_iam_policy_document" "power" {
  statement {
    actions   = ["ec2:StartInstances"]
    resources = [aws_instance.line.arn]
  }
  statement {
    actions   = ["ec2:DescribeInstances"]
    resources = ["*"] # Describe* cannot be limited to one instance
  }
  statement {
    actions   = ["ssm:GetParameter"]
    resources = [aws_ssm_parameter.generated["start-token"].arn]
  }
  statement {
    actions   = ["cloudwatch:SetAlarmState"]
    resources = [aws_cloudwatch_metric_alarm.auto_stop.arn]
  }
  statement {
    actions   = ["cloudwatch:PutMetricData"]
    resources = ["*"] # no resource ARN for metrics; limited by namespace
    condition {
      test     = "StringEquals"
      variable = "cloudwatch:namespace"
      values   = [local.metric_namespace]
    }
  }
  statement {
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.power.arn}:*"]
  }
}

resource "aws_iam_role_policy" "power" {
  name   = "${local.name}-power"
  role   = aws_iam_role.power.id
  policy = data.aws_iam_policy_document.power.json
}

resource "aws_cloudwatch_log_group" "power" {
  name              = "/aws/lambda/${local.name}-power"
  retention_in_days = 14
}

resource "aws_lambda_function" "power" {
  function_name    = "${local.name}-power"
  role             = aws_iam_role.power.arn
  runtime          = "python3.12"
  handler          = "power.handler"
  filename         = data.archive_file.power.output_path
  source_code_hash = data.archive_file.power.output_base64sha256
  timeout          = 15
  memory_size      = 128

  # a leaked link cannot run up the bill or exhaust the account's concurrency
  reserved_concurrent_executions = var.power_reserved_concurrency

  environment {
    variables = {
      INSTANCE_ID     = aws_instance.line.id
      TOKEN_PARAMETER = aws_ssm_parameter.generated["start-token"].name
      IDLE_ALARM      = aws_cloudwatch_metric_alarm.auto_stop.alarm_name
    }
  }
  depends_on = [aws_cloudwatch_log_group.power]
}

resource "aws_lambda_function_url" "power" {
  function_name      = aws_lambda_function.power.function_name
  authorization_type = "NONE" # the link carries a long random token, checked in the function
}

# ---------------------------------------------------------------- cost guard
resource "aws_budgets_budget" "monthly" {
  name         = "${local.name}-monthly"
  budget_type  = "COST"
  limit_amount = tostring(var.budget_limit_usd)
  limit_unit   = "USD"
  time_unit    = "MONTHLY"

  notification {
    comparison_operator        = "GREATER_THAN"
    threshold                  = 80
    threshold_type             = "PERCENTAGE"
    notification_type          = "ACTUAL"
    subscriber_email_addresses = [var.budget_email]
  }
  notification {
    comparison_operator        = "GREATER_THAN"
    threshold                  = 100
    threshold_type             = "PERCENTAGE"
    notification_type          = "FORECASTED"
    subscriber_email_addresses = [var.budget_email]
  }
}
