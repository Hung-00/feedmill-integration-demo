# EC2 host chạy các thành phần KHÔNG phải của mình deploy: RabbitMQ (self-hosted, rẻ hơn ~$120/tháng so với
# Amazon MQ) và 2 hệ thống nguồn giả lập (ERP, trạm cân). Không SSH, không mở port ra Internet:
# quản trị qua SSM Session Manager.

data "aws_ssm_parameter" "al2023_arm64" {
  name = "/aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-arm64"
}

resource "aws_iam_role" "host" {
  name = "${local.name}-host"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "ec2.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })
}

resource "aws_iam_role_policy_attachment" "host_ssm" {
  role       = aws_iam_role.host.name
  policy_arn = "arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore" # Session Manager thay cho SSH
}

resource "aws_iam_role_policy_attachment" "host_ecr" {
  role       = aws_iam_role.host.name
  policy_arn = "arn:aws:iam::aws:policy/AmazonEC2ContainerRegistryReadOnly"
}

resource "aws_iam_role_policy" "host" {
  name = "read-own-secrets-write-logs"
  role = aws_iam_role.host.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect   = "Allow"
        Action   = "ssm:GetParameter"
        Resource = [aws_ssm_parameter.rabbitmq_password.arn, aws_ssm_parameter.admin_token.arn]
      },
      {
        Effect   = "Allow"
        Action   = ["logs:CreateLogStream", "logs:PutLogEvents"]
        Resource = "${aws_cloudwatch_log_group.host.arn}:*"
      },
    ]
  })
}

resource "aws_iam_instance_profile" "host" {
  name = "${local.name}-host"
  role = aws_iam_role.host.name
}

resource "aws_instance" "host" {
  ami                         = data.aws_ssm_parameter.al2023_arm64.value
  instance_type               = var.host_instance_type
  subnet_id                   = aws_subnet.public[0].id
  vpc_security_group_ids      = [aws_security_group.host.id]
  associate_public_ip_address = true # chỉ để đi ra Internet (kéo image); SG không mở inbound từ ngoài
  iam_instance_profile        = aws_iam_instance_profile.host.name

  credit_specification {
    cpu_credits = "standard" # không phát sinh phí CPU burst ngoài dự kiến
  }

  metadata_options {
    http_tokens                 = "required" # IMDSv2
    http_put_response_hop_limit = 1          # container trên host không lấy được credential của instance
  }

  root_block_device {
    volume_type = "gp3"
    volume_size = 10
    encrypted   = true
  }

  user_data = replace(templatefile("${path.module}/host-user-data.sh.tftpl", {
    region            = var.region
    repo_url          = aws_ecr_repository.app.repository_url
    image_tag         = var.image_tag
    log_group         = aws_cloudwatch_log_group.host.name
    rabbit_user       = local.mq_user
    rabbit_pass_param = aws_ssm_parameter.rabbitmq_password.name
    admin_token_param = aws_ssm_parameter.admin_token.name
  }), "\r", "") # checkout trên Windows có thể thành CRLF → bash trên Linux sẽ lỗi

  tags = { Name = "${local.name}-host" }

  lifecycle {
    # User data chỉ chạy lúc boot lần đầu. Không thay host khi có AMI mới hay đổi image_tag
    # (mất dữ liệu RabbitMQ). Muốn dựng lại host: terraform apply -replace=aws_instance.host
    ignore_changes = [ami, user_data]
  }

  depends_on = [aws_iam_role_policy.host]
}
