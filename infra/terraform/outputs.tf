output "instance_id" { value = aws_instance.line.id }
output "public_ip" { value = aws_eip.line.public_ip }
output "recordings_bucket" { value = aws_s3_bucket.recordings.bucket }
output "artifacts_bucket" {
  description = "Private bucket for code tarballs (code/, expire after 1 day) and the Terraform state (state/)."
  value       = aws_s3_bucket.artifacts.bucket
}
output "ssm_prefix" { value = local.ssm_prefix }
output "idle_alarm" { value = aws_cloudwatch_metric_alarm.auto_stop.alarm_name }
output "start_url_without_token" {
  description = "Add ?token=<value of /ai-support-line/start-token in SSM> to start the server."
  value       = aws_lambda_function_url.power.function_url
}
