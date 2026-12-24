output "bucket" {
  description = "Set SEATRIAL_BUCKET to this in CI"
  value       = aws_s3_bucket.reports.id
}

output "gate_function" {
  description = "Set SEATRIAL_GATE to this in CI, unless it is seatrial-gate"
  value       = aws_lambda_function.all["gate"].function_name
}

output "ci_role" {
  description = "Role for GitHub Actions"
  value       = one(aws_iam_role.ci[*].arn)
}

output "table" { value = aws_dynamodb_table.builds.name }
output "queue_url" { value = aws_sqs_queue.reports.url }
output "dead_queue_url" { value = aws_sqs_queue.dead.url }
