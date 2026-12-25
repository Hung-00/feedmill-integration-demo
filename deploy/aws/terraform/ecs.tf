resource "aws_ecs_cluster" "main" {
  name = local.name
  setting {
    name  = "containerInsights"
    value = "disabled" # tiết kiệm chi phí; metric chính lấy từ log (monitoring.tf)
  }
}

resource "aws_cloudwatch_log_group" "integration" {
  name              = "/ecs/${local.name}/integration"
  retention_in_days = 7
}

resource "aws_cloudwatch_log_group" "etl" {
  name              = "/ecs/${local.name}/etl"
  retention_in_days = 7
}

resource "aws_cloudwatch_log_group" "host" {
  name              = "/ec2/${local.name}/host"
  retention_in_days = 7
}

# Execution role: quyền của ECS agent (kéo image, ghi log, đọc đúng 3 secret). App không gọi AWS API
# nên không cần task role.
resource "aws_iam_role" "task_execution" {
  name = "${local.name}-task-execution"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "ecs-tasks.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })
}

resource "aws_iam_role_policy_attachment" "task_execution" {
  role       = aws_iam_role.task_execution.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AmazonECSTaskExecutionRolePolicy"
}

resource "aws_iam_role_policy" "task_execution_secrets" {
  name = "read-app-secrets"
  role = aws_iam_role.task_execution.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect = "Allow"
      Action = "ssm:GetParameters"
      Resource = [
        aws_ssm_parameter.database_url.arn,
        aws_ssm_parameter.rabbitmq_url.arn,
        aws_ssm_parameter.admin_token.arn,
      ]
    }]
  })
}

locals {
  image = "${aws_ecr_repository.app.repository_url}:${var.image_tag}"
  runtime_platform = {
    cpu_architecture        = "ARM64" # Graviton: rẻ hơn ~20% so với x86
    operating_system_family = "LINUX"
  }
}

# Task definition ban đầu. Các bản sau do deploy/aws/release.sh đăng ký (đổi image/cấu hình),
# Terraform chỉ quản lý hạ tầng → service bỏ qua thay đổi task_definition (xem lifecycle bên dưới).
resource "aws_ecs_task_definition" "integration" {
  family                   = "${local.name}-integration"
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = 256
  memory                   = 512
  execution_role_arn       = aws_iam_role.task_execution.arn

  runtime_platform {
    cpu_architecture        = local.runtime_platform.cpu_architecture
    operating_system_family = local.runtime_platform.operating_system_family
  }

  container_definitions = jsonencode([{
    name         = "integration"
    image        = local.image
    essential    = true
    portMappings = [{ containerPort = 8080, protocol = "tcp" }]
    environment = [
      { name = "ERP_URL", value = "http://${local.host_dns}:8001" },
      { name = "WEIGHBRIDGE_URL", value = "http://${local.host_dns}:8002" },
      { name = "POLL_INTERVAL", value = "5" },
      { name = "FAIL_HEALTHCHECK", value = "false" },
    ]
    secrets = [
      { name = "DATABASE_URL", valueFrom = aws_ssm_parameter.database_url.arn },
      { name = "RABBITMQ_URL", valueFrom = aws_ssm_parameter.rabbitmq_url.arn },
      { name = "ADMIN_TOKEN", valueFrom = aws_ssm_parameter.admin_token.arn },
    ]
    # Liveness (/health/live) chứ không phải readiness (/health): DB hay RabbitMQ chập chờn thì task
    # vẫn sống và tự kết nối lại, không bị ECS giết liên tục. Self-check lúc khởi động fail → 503 → unhealthy.
    healthCheck = {
      command     = ["CMD-SHELL", "python -c \"import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/health/live', timeout=3)\" || exit 1"]
      interval    = 10
      timeout     = 5
      retries     = 3
      startPeriod = 20
    }
    logConfiguration = {
      logDriver = "awslogs"
      options = {
        awslogs-group         = aws_cloudwatch_log_group.integration.name
        awslogs-region        = var.region
        awslogs-stream-prefix = "integration"
      }
    }
  }])
}

resource "aws_ecs_task_definition" "etl" {
  family                   = "${local.name}-etl"
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = 256
  memory                   = 512
  execution_role_arn       = aws_iam_role.task_execution.arn

  runtime_platform {
    cpu_architecture        = local.runtime_platform.cpu_architecture
    operating_system_family = local.runtime_platform.operating_system_family
  }

  container_definitions = jsonencode([{
    name      = "etl"
    image     = local.image
    essential = true
    command   = ["python", "-m", "etl.production_etl", "data/inbox"]
    secrets = [
      { name = "DATABASE_URL", valueFrom = aws_ssm_parameter.database_url.arn },
    ]
    logConfiguration = {
      logDriver = "awslogs"
      options = {
        awslogs-group         = aws_cloudwatch_log_group.etl.name
        awslogs-region        = var.region
        awslogs-stream-prefix = "etl"
      }
    }
  }])
}

resource "aws_ecs_service" "integration" {
  name                   = "integration"
  cluster                = aws_ecs_cluster.main.id
  task_definition        = aws_ecs_task_definition.integration.arn
  desired_count          = 1
  launch_type            = "FARGATE"
  propagate_tags         = "SERVICE"
  enable_execute_command = false

  # Rolling update: task mới chạy song song task cũ, task cũ chỉ bị thay khi task mới healthy.
  # 2 bản cùng poll trong ít phút vẫn an toàn nhờ at-least-once + upsert idempotent.
  deployment_minimum_healthy_percent = 100
  deployment_maximum_percent         = 200

  # Bản mới liên tục fail health check → ECS dừng deploy và tự quay về bản chạy tốt gần nhất
  deployment_circuit_breaker {
    enable   = true
    rollback = true
  }

  network_configuration {
    subnets          = aws_subnet.public[*].id
    security_groups  = [aws_security_group.app.id]
    assign_public_ip = true # đi ra Internet để kéo image/đọc SSM mà không cần NAT Gateway
  }

  service_registries {
    registry_arn   = aws_service_discovery_service.integration.arn
    container_name = "integration"
    container_port = 8080
  }

  lifecycle {
    # task_definition: release.sh quản lý phiên bản; desired_count: pause.sh / resume.sh
    ignore_changes = [task_definition, desired_count]
  }

  depends_on = [
    aws_iam_role_policy.task_execution_secrets,
    aws_iam_role_policy_attachment.task_execution,
  ]
}
