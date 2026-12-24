data "archive_file" "code" {
  type        = "zip"
  source_dir  = "${path.module}/../src"
  output_path = "${path.module}/.build/seatrial.zip"
  excludes    = ["**/__pycache__/**", "**/*.egg-info/**"]
}

locals {
  table_arns = [aws_dynamodb_table.builds.arn, "${aws_dynamodb_table.builds.arn}/index/*"]
  bucket_arn = aws_s3_bucket.reports.arn

  # Each function gets only the permissions that its code uses.
  functions = {
    ingest = {
      timeout = var.ingest_timeout
      memory  = 512
      env     = {}
      allow = [
        { actions = ["s3:GetObject"], resources = ["${local.bucket_arn}/reports/*"] },
        { actions = ["dynamodb:PutItem", "dynamodb:Query"], resources = local.table_arns },
        { actions = ["sqs:ReceiveMessage", "sqs:DeleteMessage", "sqs:GetQueueAttributes"], resources = [aws_sqs_queue.reports.arn] },
      ]
    }
    judge = {
      timeout = 300
      memory  = 1024
      env     = { BUCKET = local.bucket, MAIN_BRANCH = var.main_branch }
      allow = [
        { actions = ["s3:GetObject"], resources = ["${local.bucket_arn}/reports/*", "${local.bucket_arn}/state/*"] },
        { actions = ["s3:ListBucket"], resources = [local.bucket_arn] }, # otherwise a missing file looks like a forbidden one
        { actions = ["s3:PutObject"], resources = ["${local.bucket_arn}/state/*"] },
        { actions = ["dynamodb:PutItem", "dynamodb:Query"], resources = local.table_arns },
      ]
    }
    gate = {
      timeout = 30
      memory  = 512
      env     = { GATE_ALARMS = join(",", var.gate_alarms) }
      allow = [
        { actions = ["dynamodb:Query"], resources = local.table_arns },
        { actions = ["cloudwatch:DescribeAlarms"], resources = ["*"] },
      ]
    }
    redrive = {
      timeout = 300
      memory  = 256
      env = {
        BUCKET         = local.bucket
        QUEUE_URL      = aws_sqs_queue.reports.url
        DEAD_QUEUE_URL = aws_sqs_queue.dead.url
        TOPIC_ARN      = aws_sns_topic.alerts.arn
      }
      allow = [
        { actions = ["sqs:ReceiveMessage", "sqs:DeleteMessage"], resources = [aws_sqs_queue.dead.arn] },
        { actions = ["sqs:SendMessage"], resources = [aws_sqs_queue.reports.arn] },
        { actions = ["s3:PutObject"], resources = ["${local.bucket_arn}/parked/*"] },
        { actions = ["sns:Publish"], resources = [aws_sns_topic.alerts.arn] },
      ]
    }
  }
}

resource "aws_lambda_function" "all" {
  for_each         = local.functions
  function_name    = "${var.name}-${each.key}"
  role             = aws_iam_role.function[each.key].arn
  handler          = "seatrial.aws.${each.key}.handler"
  runtime          = "python3.12"
  architectures    = [var.architecture]
  filename         = data.archive_file.code.output_path
  source_code_hash = data.archive_file.code.output_base64sha256
  timeout          = each.value.timeout
  memory_size      = each.value.memory
  environment { variables = merge({ TABLE = aws_dynamodb_table.builds.name }, each.value.env) }
  depends_on = [aws_cloudwatch_log_group.function, aws_iam_role_policy.function]
}

resource "aws_cloudwatch_log_group" "function" {
  for_each          = local.functions
  name              = "/aws/lambda/${var.name}-${each.key}"
  retention_in_days = 30
}

data "aws_iam_policy_document" "assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["lambda.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "function" {
  for_each           = local.functions
  name               = "${var.name}-${each.key}"
  assume_role_policy = data.aws_iam_policy_document.assume.json
}

data "aws_iam_policy_document" "function" {
  for_each = local.functions
  dynamic "statement" {
    for_each = each.value.allow
    content {
      actions   = statement.value.actions
      resources = statement.value.resources
    }
  }
  statement {
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.function[each.key].arn}:*"]
  }
  statement {
    actions   = ["cloudwatch:PutMetricData"]
    resources = ["*"]
    condition {
      test     = "StringEquals"
      variable = "cloudwatch:namespace"
      values   = ["Seatrial"]
    }
  }
}

resource "aws_iam_role_policy" "function" {
  for_each = local.functions
  role     = aws_iam_role.function[each.key].id
  policy   = data.aws_iam_policy_document.function[each.key].json
}

resource "aws_lambda_event_source_mapping" "reports" {
  event_source_arn        = aws_sqs_queue.reports.arn
  function_name           = aws_lambda_function.all["ingest"].arn
  batch_size              = 10
  function_response_types = ["ReportBatchItemFailures"]
  scaling_config { maximum_concurrency = 20 }
}

# An alarm acts only when it starts to fire. The schedule for `redrive` catches later dead letters.

locals {
  schedules = { judge = var.judge_schedule, redrive = var.redrive_schedule }
}

resource "aws_cloudwatch_event_rule" "schedule" {
  for_each            = local.schedules
  name                = "${var.name}-${each.key}"
  schedule_expression = each.value
}

resource "aws_cloudwatch_event_target" "schedule" {
  for_each = local.schedules
  rule     = aws_cloudwatch_event_rule.schedule[each.key].name
  arn      = aws_lambda_function.all[each.key].arn
}

resource "aws_lambda_permission" "schedule" {
  for_each      = local.schedules
  statement_id  = "schedule"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.all[each.key].function_name
  principal     = "events.amazonaws.com"
  source_arn    = aws_cloudwatch_event_rule.schedule[each.key].arn
}
