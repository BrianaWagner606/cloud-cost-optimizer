output "report_bucket"         { value = aws_s3_bucket.reports.bucket }
output "lambda_function_name"  { value = aws_lambda_function.optimizer.function_name }
output "sns_topic_arn"         { value = aws_sns_topic.digest.arn }
output "schedule"              { value = aws_cloudwatch_event_rule.weekly.schedule_expression }
