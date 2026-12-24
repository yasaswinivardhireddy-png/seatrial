resource "aws_sns_topic" "alerts" {
  name = "${var.name}-alerts"
}

resource "aws_sns_topic_subscription" "email" {
  count     = var.alert_email == null ? 0 : 1
  topic_arn = aws_sns_topic.alerts.arn
  protocol  = "email"
  endpoint  = var.alert_email
}

# Dead letters do not need a person at first: their alarm calls the redrive function.

resource "aws_sns_topic" "dead" {
  name = "${var.name}-dead-letters"
}

resource "aws_sns_topic_subscription" "redrive" {
  topic_arn = aws_sns_topic.dead.arn
  protocol  = "lambda"
  endpoint  = aws_lambda_function.all["redrive"].arn
}

resource "aws_lambda_permission" "redrive" {
  statement_id  = "alarm"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.all["redrive"].function_name
  principal     = "sns.amazonaws.com"
  source_arn    = aws_sns_topic.dead.arn
}

resource "aws_cloudwatch_metric_alarm" "dead_letters" {
  alarm_name          = "${var.name}-dead-letters"
  alarm_description   = "Reports could not be stored. The redrive function handles them."
  namespace           = "AWS/SQS"
  metric_name         = "ApproximateNumberOfMessagesVisible"
  dimensions          = { QueueName = aws_sqs_queue.dead.name }
  statistic           = "Maximum"
  period              = 60
  evaluation_periods  = 1
  threshold           = 0
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.dead.arn]
}

locals {
  alarms = {
    reports-delayed = {
      description = "Reports wait for more than 5 minutes, so releases wait too."
      namespace   = "AWS/SQS", metric = "ApproximateAgeOfOldestMessage", statistic = "Maximum"
      dimensions  = { QueueName = aws_sqs_queue.reports.name }
      threshold   = 300, comparison = "GreaterThanThreshold", missing = "notBreaching", periods = 5
    }
    ingest-errors = {
      description = "The function that stores reports crashes or times out."
      namespace   = "AWS/Lambda", metric = "Errors", statistic = "Sum"
      dimensions  = { FunctionName = aws_lambda_function.all["ingest"].function_name }
      threshold   = 0, comparison = "GreaterThanThreshold", missing = "notBreaching", periods = 5
    }
    judge-stopped = {
      description = "No news about flaky tests for 20 minutes. CI keeps using the last state."
      namespace   = "Seatrial", metric = "JudgeRan", statistic = "Sum"
      dimensions  = { Suite = "all" }
      threshold   = 1, comparison = "LessThanThreshold", missing = "breaching", periods = 20
    }
  }
}

resource "aws_cloudwatch_metric_alarm" "health" {
  for_each            = local.alarms
  alarm_name          = "${var.name}-${each.key}"
  alarm_description   = each.value.description
  namespace           = each.value.namespace
  metric_name         = each.value.metric
  dimensions          = each.value.dimensions
  statistic           = each.value.statistic
  period              = 60
  evaluation_periods  = each.value.periods
  datapoints_to_alarm = each.value.periods
  threshold           = each.value.threshold
  comparison_operator = each.value.comparison
  treat_missing_data  = each.value.missing
  alarm_actions       = [aws_sns_topic.alerts.arn]
  ok_actions          = [aws_sns_topic.alerts.arn]
}

locals {
  suite = "{Seatrial,Suite} MetricName="
  widgets = [
    { title = "Build time (slowest machine)", unit = "s", metrics = [
      [{ expression = "SEARCH('${local.suite}\"BuildSeconds\"', 'p50', 3600)", label = "p50 $${PROP('Dim.Suite')}" }],
      [{ expression = "SEARCH('${local.suite}\"BuildSeconds\"', 'p95', 3600)", label = "p95 $${PROP('Dim.Suite')}" }],
    ] },
    { title = "Failed builds", unit = "share", metrics = [
      [{ expression = "SEARCH('${local.suite}\"BuildFailed\"', 'Average', 86400)", label = "$${PROP('Dim.Suite')}" }],
    ] },
    { title = "Lead time from commit to release decision", unit = "s", metrics = [
      [{ expression = "SEARCH('${local.suite}\"LeadTimeSeconds\"', 'p50', 86400)", label = "$${PROP('Dim.Suite')}" }],
    ] },
    { title = "Flaky tests", unit = "tests", metrics = [
      [{ expression = "SEARCH('${local.suite}\"KnownFlakyTests\"', 'Maximum', 3600)", label = "known $${PROP('Dim.Suite')}" }],
      [{ expression = "SEARCH('${local.suite}\"TestsFlaky\"', 'Sum', 3600)", label = "retried $${PROP('Dim.Suite')}" }],
    ] },
    { title = "Reports waiting", unit = "s", metrics = [
      ["AWS/SQS", "ApproximateAgeOfOldestMessage", "QueueName", aws_sqs_queue.reports.name, { stat = "Maximum", label = "oldest" }],
      ["AWS/SQS", "ApproximateNumberOfMessagesVisible", "QueueName", aws_sqs_queue.dead.name, { stat = "Maximum", label = "dead letters", yAxis = "right" }],
    ] },
    { title = "Functions", unit = "ms", metrics = concat(
      [for name in keys(local.functions) : ["AWS/Lambda", "Duration", "FunctionName", "${var.name}-${name}", { stat = "p95", label = name }]],
      [for name in keys(local.functions) : ["AWS/Lambda", "Errors", "FunctionName", "${var.name}-${name}", { stat = "Sum", label = "${name} errors", yAxis = "right" }]],
    ) },
  ]
}

resource "aws_cloudwatch_dashboard" "main" {
  dashboard_name = var.name
  dashboard_body = jsonencode({
    widgets = concat(
      [for i, w in local.widgets : {
        type = "metric", width = 12, height = 6, x = (i % 2) * 12, y = floor(i / 2) * 6
        properties = {
          title = w.title, region = var.region, view = "timeSeries", period = 300, metrics = w.metrics
          yAxis = { left = { label = w.unit, showUnits = false, min = 0 } }
        }
      }],
      [{
        type = "alarm", width = 24, height = 3, x = 0, y = 18
        properties = {
          title  = "Alarms"
          alarms = concat([aws_cloudwatch_metric_alarm.dead_letters.arn], values(aws_cloudwatch_metric_alarm.health)[*].arn)
        }
      }]
    )
  })
}
