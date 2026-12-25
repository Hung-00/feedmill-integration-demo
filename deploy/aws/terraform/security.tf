# Least privilege theo tầng: Internet → API Gateway → (VPC link) → ECS/EC2 → RDS.
# Không SG nào mở inbound từ 0.0.0.0/0. Terraform xoá rule egress "allow all" mặc định của AWS,
# nên SG nào không khai báo egress (RDS) thì không gọi ra ngoài được.

resource "aws_security_group" "vpclink" {
  name        = "${local.name}-vpclink"
  description = "API Gateway VPC link ENIs"
  vpc_id      = local.vpc_id
}

resource "aws_security_group" "app" {
  name        = "${local.name}-app"
  description = "ECS tasks: integration service, ETL"
  vpc_id      = local.vpc_id
}

resource "aws_security_group" "host" {
  name        = "${local.name}-host"
  description = "EC2 host: RabbitMQ, mock ERP, mock weighbridge"
  vpc_id      = local.vpc_id
}

resource "aws_security_group" "db" {
  name        = "${local.name}-db"
  description = "RDS PostgreSQL"
  vpc_id      = local.vpc_id
}

# --- API Gateway (VPC link) → Ops API và API đọc của mock ERP ---
resource "aws_vpc_security_group_egress_rule" "vpclink_to_app" {
  security_group_id            = aws_security_group.vpclink.id
  referenced_security_group_id = aws_security_group.app.id
  ip_protocol                  = "tcp"
  from_port                    = 8080
  to_port                      = 8080
}

resource "aws_vpc_security_group_egress_rule" "vpclink_to_erp" {
  security_group_id            = aws_security_group.vpclink.id
  referenced_security_group_id = aws_security_group.host.id
  ip_protocol                  = "tcp"
  from_port                    = 8001
  to_port                      = 8001
}

resource "aws_vpc_security_group_ingress_rule" "app_from_vpclink" {
  security_group_id            = aws_security_group.app.id
  referenced_security_group_id = aws_security_group.vpclink.id
  ip_protocol                  = "tcp"
  from_port                    = 8080
  to_port                      = 8080
}

resource "aws_vpc_security_group_egress_rule" "app_all" {
  security_group_id = aws_security_group.app.id
  cidr_ipv4         = "0.0.0.0/0" # ECR, SSM, CloudWatch Logs + host/RDS trong VPC
  ip_protocol       = "-1"
}

# --- ECS task → RabbitMQ / mock ERP / mock trạm cân trên EC2 host ---
resource "aws_vpc_security_group_ingress_rule" "host_from_app" {
  for_each                     = { amqp = 5672, erp = 8001, weighbridge = 8002 }
  security_group_id            = aws_security_group.host.id
  referenced_security_group_id = aws_security_group.app.id
  ip_protocol                  = "tcp"
  from_port                    = each.value
  to_port                      = each.value
}

resource "aws_vpc_security_group_ingress_rule" "host_erp_from_vpclink" {
  security_group_id            = aws_security_group.host.id
  referenced_security_group_id = aws_security_group.vpclink.id
  ip_protocol                  = "tcp"
  from_port                    = 8001
  to_port                      = 8001
}

resource "aws_vpc_security_group_egress_rule" "host_all" {
  security_group_id = aws_security_group.host.id
  cidr_ipv4         = "0.0.0.0/0" # kéo image, SSM, CloudWatch Logs
  ip_protocol       = "-1"
}

# --- ECS task → RDS ---
resource "aws_vpc_security_group_ingress_rule" "db_from_app" {
  security_group_id            = aws_security_group.db.id
  referenced_security_group_id = aws_security_group.app.id
  ip_protocol                  = "tcp"
  from_port                    = 5432
  to_port                      = 5432
}
