data "aws_availability_zones" "available" {
  state = "available"
}

# Hai chế độ:
#  - mặc định: tạo VPC riêng cho project (tách biệt, terraform destroy là sạch)
#  - existing_vpc_id: dùng VPC có sẵn (như doanh nghiệp: team hạ tầng cấp VPC, team ứng dụng chỉ thêm
#    subnet/security group của mình), hoặc khi region đã hết quota VPC. Terraform không sửa gì của VPC đó.
resource "aws_vpc" "main" {
  count                = var.existing_vpc_id == null ? 1 : 0
  cidr_block           = var.vpc_cidr
  enable_dns_support   = true # bắt buộc cho Cloud Map private DNS
  enable_dns_hostnames = true
  tags                 = { Name = var.project }
}

resource "aws_internet_gateway" "main" {
  count  = var.existing_vpc_id == null ? 1 : 0
  vpc_id = aws_vpc.main[0].id
  tags   = { Name = var.project }
}

data "aws_vpc" "existing" {
  count = var.existing_vpc_id == null ? 0 : 1
  id    = var.existing_vpc_id

  lifecycle {
    postcondition {
      condition     = self.enable_dns_support && self.enable_dns_hostnames
      error_message = "VPC có sẵn phải bật DNS resolution và DNS hostnames (Cloud Map private DNS cần)."
    }
  }
}

data "aws_internet_gateway" "existing" {
  count = var.existing_vpc_id == null ? 0 : 1
  filter {
    name   = "attachment.vpc-id"
    values = [var.existing_vpc_id]
  }
}

locals {
  name     = var.project
  azs      = slice(data.aws_availability_zones.available.names, 0, 2)
  vpc_id   = var.existing_vpc_id == null ? aws_vpc.main[0].id : data.aws_vpc.existing[0].id
  vpc_cidr = var.existing_vpc_id == null ? var.vpc_cidr : data.aws_vpc.existing[0].cidr_block
  igw_id   = var.existing_vpc_id == null ? aws_internet_gateway.main[0].id : data.aws_internet_gateway.existing[0].id
}

# Public subnet: ECS task, EC2 host, VPC link. Task/host có public IP để kéo image và gọi API AWS
# → không cần NAT Gateway (~$43/tháng). Không mở inbound từ Internet: mọi truy cập đi qua API Gateway.
resource "aws_subnet" "public" {
  count             = 2
  vpc_id            = local.vpc_id
  cidr_block        = cidrsubnet(local.vpc_cidr, 8, var.subnet_netnum_offset + count.index + 1) # mặc định x.x.1.0/24, x.x.2.0/24
  availability_zone = local.azs[count.index]
  tags              = { Name = "${local.name}-public-${local.azs[count.index]}" }
}

# Subnet dữ liệu: chỉ dành cho RDS, route table riêng không có đường ra Internet
resource "aws_subnet" "data" {
  count             = 2
  vpc_id            = local.vpc_id
  cidr_block        = cidrsubnet(local.vpc_cidr, 8, var.subnet_netnum_offset + count.index + 11) # mặc định x.x.11.0/24, x.x.12.0/24
  availability_zone = local.azs[count.index]
  tags              = { Name = "${local.name}-data-${local.azs[count.index]}" }
}

resource "aws_route_table" "public" {
  vpc_id = local.vpc_id
  route {
    cidr_block = "0.0.0.0/0"
    gateway_id = local.igw_id
  }
  tags = { Name = "${local.name}-public" }
}

resource "aws_route_table_association" "public" {
  count          = 2
  subnet_id      = aws_subnet.public[count.index].id
  route_table_id = aws_route_table.public.id
}

# Gắn route table riêng (chỉ có route nội bộ VPC) thay vì để subnet dùng main route table của VPC,
# vì main route table của VPC có sẵn (vd. default VPC) thường trỏ 0.0.0.0/0 ra Internet Gateway
resource "aws_route_table" "data" {
  vpc_id = local.vpc_id
  tags   = { Name = "${local.name}-data" }
}

resource "aws_route_table_association" "data" {
  count          = 2
  subnet_id      = aws_subnet.data[count.index].id
  route_table_id = aws_route_table.data.id
}
