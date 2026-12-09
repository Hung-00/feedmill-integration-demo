# Cloud Map: DNS nội bộ feedmill.internal + danh bạ endpoint cho API Gateway (VPC link) tìm tới service
# mà không cần Load Balancer (~$18/tháng).

resource "aws_service_discovery_private_dns_namespace" "main" {
  name        = local.internal_domain
  description = "Service discovery noi bo cho ${local.name}"
  vpc         = local.vpc_id
}

# ECS tự đăng ký/huỷ IP:port của task. SRV record mang theo port → API Gateway biết gọi cổng 8080.
# ECS cập nhật trạng thái healthy theo container health check → API Gateway chỉ gọi task khoẻ.
resource "aws_service_discovery_service" "integration" {
  name          = "integration"
  force_destroy = true

  dns_config {
    namespace_id   = aws_service_discovery_private_dns_namespace.main.id
    routing_policy = "MULTIVALUE"
    dns_records {
      type = "SRV"
      ttl  = 10
    }
  }

  health_check_custom_config {
    failure_threshold = 1
  }
}

# EC2 host: host.feedmill.internal → IP private của host (ECS task dùng để gọi RabbitMQ, ERP, trạm cân)
resource "aws_service_discovery_service" "host" {
  name          = "host"
  force_destroy = true

  dns_config {
    namespace_id   = aws_service_discovery_private_dns_namespace.main.id
    routing_policy = "MULTIVALUE"
    dns_records {
      type = "A"
      ttl  = 60
    }
  }
}

resource "aws_service_discovery_instance" "host" {
  instance_id = "ec2-host"
  service_id  = aws_service_discovery_service.host.id
  attributes = {
    AWS_INSTANCE_IPV4 = aws_instance.host.private_ip
    AWS_INSTANCE_PORT = "8001" # cổng mock ERP: API Gateway dùng thuộc tính này cho route /erp/*
  }
}
