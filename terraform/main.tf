locals {
  account_id = data.aws_caller_identity.current.account_id
  prefix     = "${var.project_name}-${var.environment}"
}

# ── S3 — cost reports ─────────────────────────────────────────────────────────

resource "aws_s3_bucket" "reports" {
  bucket        = "${local.prefix}-reports-${local.account_id}"
  force_destroy = true
}
resource "aws_s3_bucket_versioning" "reports" {
  bucket = aws_s3_bucket.reports.id
  versioning_configuration { status = "Enabled" }
}
resource "aws_s3_bucket_public_access_block" "reports" {
  bucket                  = aws_s3_bucket.reports.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}
resource "aws_s3_bucket_lifecycle_configuration" "reports" {
  bucket = aws_s3_bucket.reports.id
  rule {
    id     = "expire-old-reports"
    status = "Enabled"
    filter { prefix = "reports/" }
    expiration { days = 365 }
  }
}

# ── SNS ───────────────────────────────────────────────────────────────────────

resource "aws_sns_topic" "digest" {
  name = "${local.prefix}-digest"
}
resource "aws_sns_topic_subscription" "email" {
  topic_arn = aws_sns_topic.digest.arn
  protocol  = "email"
  endpoint  = var.alert_email
}

# ── IAM — Lambda role ─────────────────────────────────────────────────────────

resource "aws_iam_role" "lambda" {
  name = "${local.prefix}-lambda-role"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{ Effect = "Allow"; Principal = { Service = "lambda.amazonaws.com" }; Action = "sts:AssumeRole" }]
  })
}

resource "aws_iam_role_policy" "lambda_policy" {
  name = "cost-optimizer-policy"
  role = aws_iam_role.lambda.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      { Effect = "Allow"; Action = ["logs:CreateLogGroup","logs:CreateLogStream","logs:PutLogEvents"]; Resource = "arn:aws:logs:*:*:*" },
      { Effect = "Allow"; Action = ["s3:PutObject","s3:GetObject","s3:ListBucket"]; Resource = [aws_s3_bucket.reports.arn, "${aws_s3_bucket.reports.arn}/*"] },
      { Effect = "Allow"; Action = "sns:Publish"; Resource = aws_sns_topic.digest.arn },
      # Compute Optimizer — read-only
      { Effect = "Allow"; Action = ["compute-optimizer:GetEC2InstanceRecommendations","compute-optimizer:GetLambdaFunctionRecommendations","compute-optimizer:GetECSServiceRecommendations"]; Resource = "*" },
      # EC2/RDS/Lambda tag audit
      { Effect = "Allow"; Action = ["ec2:DescribeInstances","ec2:DescribeTags","rds:DescribeDBClusters","rds:ListTagsForResource","lambda:ListFunctions","lambda:ListTags"]; Resource = "*" },
      # Cost Explorer — read-only
      { Effect = "Allow"; Action = ["ce:GetCostAndUsage","ce:GetRightsizingRecommendation"]; Resource = "*" },
    ]
  })
}

# ── Lambda ────────────────────────────────────────────────────────────────────

data "archive_file" "lambda_zip" {
  type        = "zip"
  source_dir  = "${path.root}/../lambda"
  output_path = "${path.root}/lambda_package.zip"
}

resource "aws_lambda_function" "optimizer" {
  function_name    = local.prefix
  role             = aws_iam_role.lambda.arn
  runtime          = "python3.12"
  handler          = "handler.handler"
  filename         = data.archive_file.lambda_zip.output_path
  source_code_hash = data.archive_file.lambda_zip.output_base64sha256
  timeout          = 300
  memory_size      = 512

  environment {
    variables = {
      REPORT_BUCKET      = aws_s3_bucket.reports.bucket
      SNS_TOPIC_ARN      = aws_sns_topic.digest.arn
      REQUIRED_TAGS      = var.required_tags
      COST_THRESHOLD_USD = var.cost_threshold_usd
    }
  }
}

resource "aws_cloudwatch_log_group" "lambda" {
  name              = "/aws/lambda/${local.prefix}"
  retention_in_days = 30
}

# ── EventBridge — weekly schedule ─────────────────────────────────────────────

resource "aws_cloudwatch_event_rule" "weekly" {
  name                = "${local.prefix}-weekly"
  schedule_expression = var.schedule
  description         = "Weekly cost optimization report"
}

resource "aws_cloudwatch_event_target" "lambda" {
  rule = aws_cloudwatch_event_rule.weekly.name
  arn  = aws_lambda_function.optimizer.arn
}

resource "aws_lambda_permission" "eventbridge" {
  statement_id  = "AllowEventBridge"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.optimizer.function_name
  principal     = "events.amazonaws.com"
  source_arn    = aws_cloudwatch_event_rule.weekly.arn
}
