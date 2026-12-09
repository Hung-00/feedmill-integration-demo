# Bí mật sinh ngẫu nhiên, lưu ở SSM Parameter Store (SecureString, mã hoá KMS; bản standard miễn phí).
# ECS inject vào container qua "secrets" lúc khởi động → không nằm trong task definition hay image.
# Lưu ý: giá trị vẫn có trong terraform.tfstate → state để local và đã gitignore.

locals {
  ssm_prefix      = "/${var.project}"
  db_user         = "feedmill"
  mq_user         = "feedmill"
  internal_domain = "feedmill.internal"
  host_dns        = "host.${local.internal_domain}" # EC2 host (RabbitMQ, mock ERP, mock trạm cân)
}

# Chỉ chữ và số: dùng thẳng trong URL kết nối mà không cần URL-encode
resource "random_password" "db" {
  length  = 32
  special = false
}

resource "random_password" "rabbitmq" {
  length  = 32
  special = false
}

resource "random_password" "admin_token" {
  length  = 40
  special = false
}

resource "aws_ssm_parameter" "database_url" {
  name        = "${local.ssm_prefix}/database-url"
  description = "DATABASE_URL cho integration service và ETL"
  type        = "SecureString"
  value       = "postgresql://${local.db_user}:${random_password.db.result}@${aws_db_instance.main.address}:${aws_db_instance.main.port}/${aws_db_instance.main.db_name}?sslmode=require"
}

resource "aws_ssm_parameter" "rabbitmq_url" {
  name        = "${local.ssm_prefix}/rabbitmq-url"
  description = "RABBITMQ_URL cho integration service"
  type        = "SecureString"
  value       = "amqp://${local.mq_user}:${random_password.rabbitmq.result}@${local.host_dns}:5672/%2F"
}

resource "aws_ssm_parameter" "rabbitmq_password" {
  name        = "${local.ssm_prefix}/rabbitmq-password"
  description = "Mật khẩu user RabbitMQ, EC2 host đọc lúc khởi tạo"
  type        = "SecureString"
  value       = random_password.rabbitmq.result
}

resource "aws_ssm_parameter" "admin_token" {
  name        = "${local.ssm_prefix}/admin-token"
  description = "Header X-Admin-Token cho /admin/* (replay DLQ, chaos)"
  type        = "SecureString"
  value       = random_password.admin_token.result
}
