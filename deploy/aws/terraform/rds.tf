resource "aws_db_subnet_group" "main" {
  name       = local.name
  subnet_ids = aws_subnet.data[*].id
}

# PostgreSQL managed: backup tự động, vá lỗi minor version, mã hoá lưu trữ.
# Single-AZ cho demo; production nên bật multi_az (gấp đôi chi phí) và deletion_protection.
resource "aws_db_instance" "main" {
  identifier     = local.name
  engine         = "postgres"
  engine_version = "16" # bản minor mới nhất của 16, tự nâng minor trong maintenance window
  instance_class = var.db_instance_class

  allocated_storage = 20
  storage_type      = "gp3"
  storage_encrypted = true

  db_name  = "integration"
  username = local.db_user
  password = random_password.db.result

  db_subnet_group_name   = aws_db_subnet_group.main.name
  vpc_security_group_ids = [aws_security_group.db.id]
  publicly_accessible    = false
  multi_az               = false

  backup_retention_period    = 1
  backup_window              = "18:00-18:30"         # UTC = 01:00 giờ Việt Nam
  maintenance_window         = "sun:19:00-sun:20:00" # UTC = 02:00 sáng thứ Hai giờ Việt Nam
  auto_minor_version_upgrade = true
  apply_immediately          = true

  skip_final_snapshot          = true  # demo: down.sh xoá sạch, không để lại snapshot tính phí
  deletion_protection          = false # production: true
  copy_tags_to_snapshot        = true
  performance_insights_enabled = false
}
