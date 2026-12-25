# Cửa vào duy nhất từ Internet: API Gateway HTTP API (HTTPS, throttling, access log).
# VPC link + Cloud Map đi thẳng vào private IP của service, không cần Load Balancer.
#   GET/POST /*              → Ops API của integration service (/health, /status, /metrics, /docs, /admin/*)
#   GET      /erp/*          → API đọc của mock ERP (đơn hàng, Swagger)
#   POST     /erp/admin/chaos → bật/tắt lỗi giả lập (cần X-Admin-Token)
# Các API ghi khác của mock ERP KHÔNG được public.

resource "aws_apigatewayv2_vpc_link" "main" {
  name               = local.name
  subnet_ids         = aws_subnet.public[*].id
  security_group_ids = [aws_security_group.vpclink.id]
}

resource "aws_apigatewayv2_api" "main" {
  name          = local.name
  protocol_type = "HTTP"
  description   = "Feed mill integration demo: Ops API + mock ERP"
}

resource "aws_apigatewayv2_integration" "ops" {
  api_id                 = aws_apigatewayv2_api.main.id
  integration_type       = "HTTP_PROXY"
  integration_method     = "ANY"
  connection_type        = "VPC_LINK"
  connection_id          = aws_apigatewayv2_vpc_link.main.id
  integration_uri        = aws_service_discovery_service.integration.arn
  payload_format_version = "1.0"
  timeout_milliseconds   = 15000
}

resource "aws_apigatewayv2_integration" "erp_read" {
  api_id                 = aws_apigatewayv2_api.main.id
  integration_type       = "HTTP_PROXY"
  integration_method     = "GET"
  connection_type        = "VPC_LINK"
  connection_id          = aws_apigatewayv2_vpc_link.main.id
  integration_uri        = aws_service_discovery_service.host.arn
  payload_format_version = "1.0"
  request_parameters     = { "overwrite:path" = "/$request.path.proxy" } # /erp/docs → /docs
}

resource "aws_apigatewayv2_integration" "erp_chaos" {
  api_id                 = aws_apigatewayv2_api.main.id
  integration_type       = "HTTP_PROXY"
  integration_method     = "POST"
  connection_type        = "VPC_LINK"
  connection_id          = aws_apigatewayv2_vpc_link.main.id
  integration_uri        = aws_service_discovery_service.host.arn
  payload_format_version = "1.0"
  request_parameters     = { "overwrite:path" = "/admin/chaos" }
}

resource "aws_apigatewayv2_route" "ops" {
  api_id    = aws_apigatewayv2_api.main.id
  route_key = "$default"
  target    = "integrations/${aws_apigatewayv2_integration.ops.id}"
}

resource "aws_apigatewayv2_route" "erp_read" {
  api_id    = aws_apigatewayv2_api.main.id
  route_key = "GET /erp/{proxy+}"
  target    = "integrations/${aws_apigatewayv2_integration.erp_read.id}"
}

resource "aws_apigatewayv2_route" "erp_chaos" {
  api_id    = aws_apigatewayv2_api.main.id
  route_key = "POST /erp/admin/chaos"
  target    = "integrations/${aws_apigatewayv2_integration.erp_chaos.id}"
}

resource "aws_cloudwatch_log_group" "api" {
  name              = "/apigw/${local.name}"
  retention_in_days = 7
}

resource "aws_apigatewayv2_stage" "default" {
  api_id      = aws_apigatewayv2_api.main.id
  name        = "$default"
  auto_deploy = true

  # Chặn lạm dụng / phát sinh chi phí: tối đa 10 request/giây, burst 20
  default_route_settings {
    throttling_rate_limit  = 10
    throttling_burst_limit = 20
  }

  access_log_settings {
    destination_arn = aws_cloudwatch_log_group.api.arn
    format = jsonencode({
      requestId         = "$context.requestId"
      ip                = "$context.identity.sourceIp"
      time              = "$context.requestTime"
      method            = "$context.httpMethod"
      path              = "$context.path"
      status            = "$context.status"
      latencyMs         = "$context.responseLatency"
      integrationStatus = "$context.integrationStatus"
      integrationError  = "$context.integrationErrorMessage"
    })
  }
}
