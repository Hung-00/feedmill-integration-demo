# Một repository cho mọi thành phần (integration, ETL, mock): cùng một image, khác lệnh chạy.
resource "aws_ecr_repository" "app" {
  name = local.name
  # Tag bất biến = "build once, deploy many": tag 1.1.0 luôn là đúng một bản build,
  # nên rollback về 1.1.0 chắc chắn chạy lại đúng bản đã được kiểm chứng
  image_tag_mutability = "IMMUTABLE"
  force_delete         = true # demo: down.sh xoá được cả repository còn image

  image_scanning_configuration {
    scan_on_push = true # quét CVE cơ bản, miễn phí
  }
}

resource "aws_ecr_lifecycle_policy" "app" {
  repository = aws_ecr_repository.app.name
  policy = jsonencode({
    rules = [{
      rulePriority = 1
      description  = "Giu 15 image gan nhat"
      selection    = { tagStatus = "any", countType = "imageCountMoreThan", countNumber = 15 }
      action       = { type = "expire" }
    }]
  })
}
