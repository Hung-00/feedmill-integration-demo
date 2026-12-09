variable "region" {
  description = "AWS region (Singapore: gần Việt Nam nhất)"
  type        = string
  default     = "ap-southeast-1"
}

variable "aws_profile" {
  description = "AWS CLI profile; để null thì dùng AWS_PROFILE / profile mặc định"
  type        = string
  default     = null
}

variable "project" {
  description = "Tiền tố đặt tên cho mọi tài nguyên"
  type        = string
  default     = "feedmill-demo"
}

variable "image_tag" {
  description = "Tag image ban đầu (up.sh build + push trước khi apply). Các bản sau phát hành bằng release.sh"
  type        = string
  default     = "1.0.0"
}

variable "vpc_cidr" {
  description = "CIDR của VPC mới (bỏ qua khi dùng existing_vpc_id)"
  type        = string
  default     = "10.20.0.0/16"
}

variable "existing_vpc_id" {
  description = "Dùng VPC có sẵn thay vì tạo mới (VPC cần có Internet Gateway, bật DNS). null = tạo VPC riêng"
  type        = string
  default     = null
}

variable "subnet_netnum_offset" {
  description = "Dịch các subnet /24 của project để không trùng subnet đang có trong VPC (vd. 200 → x.x.201.0/24)"
  type        = number
  default     = 0
}

variable "host_instance_type" {
  description = "EC2 chạy RabbitMQ + mock ERP + mock trạm cân (Graviton, 1 GB RAM + 1 GB swap là đủ cho demo)"
  type        = string
  default     = "t4g.micro"
}

variable "db_instance_class" {
  type    = string
  default = "db.t4g.micro"
}

variable "alert_email" {
  description = "Email nhận cảnh báo DLQ qua SNS (để trống = không gửi; nếu điền phải bấm xác nhận trong email)"
  type        = string
  default     = ""
}
