# Các script trong deploy/aws/ đọc những giá trị này qua `terraform output -raw <tên>`

output "api_url" {
  description = "URL public (API Gateway): /health, /status, /docs, /erp/docs"
  value       = aws_apigatewayv2_api.main.api_endpoint
}

output "region" {
  value = var.region
}

output "ecr_repository_url" {
  value = aws_ecr_repository.app.repository_url
}

output "ecs_cluster" {
  value = aws_ecs_cluster.main.name
}

output "ecs_service" {
  value = aws_ecs_service.integration.name
}

output "etl_task_family" {
  value = aws_ecs_task_definition.etl.family
}

output "integration_task_family" {
  value = aws_ecs_task_definition.integration.family
}

output "app_subnet_ids" {
  value = join(",", aws_subnet.public[*].id)
}

output "app_security_group_id" {
  value = aws_security_group.app.id
}

output "host_instance_id" {
  value = aws_instance.host.id
}

output "db_instance_id" {
  value = aws_db_instance.main.identifier
}

output "admin_token_parameter" {
  description = "Lấy token: aws ssm get-parameter --with-decryption --name <giá trị> --query Parameter.Value --output text"
  value       = aws_ssm_parameter.admin_token.name
}

output "log_group_integration" {
  value = aws_cloudwatch_log_group.integration.name
}

output "log_group_etl" {
  value = aws_cloudwatch_log_group.etl.name
}

output "log_group_host" {
  value = aws_cloudwatch_log_group.host.name
}
