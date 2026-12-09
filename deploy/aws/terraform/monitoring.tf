# Giám sát dựa trên log có sẵn (không cần agent): metric filter đếm dòng log → alarm → SNS.

resource "aws_sns_topic" "alerts" {
  name = "${local.name}-alerts"
}

resource "aws_sns_topic_subscription" "email" {
  count     = var.alert_email == "" ? 0 : 1
  topic_arn = aws_sns_topic.alerts.arn
  protocol  = "email"
  endpoint  = var.alert_email
}

# Message vào DLQ = dữ liệu cần người xử lý (sửa mapping/dữ liệu rồi replay theo RUNBOOK)
resource "aws_cloudwatch_log_metric_filter" "dead_letters" {
  name           = "${local.name}-dead-letters"
  log_group_name = aws_cloudwatch_log_group.integration.name
  pattern        = "\"DEAD_LETTER\""
  metric_transformation {
    name      = "DeadLetteredMessages"
    namespace = "FeedmillDemo"
    value     = "1"
  }
}

resource "aws_cloudwatch_metric_alarm" "dead_letters" {
  alarm_name          = "${local.name}-dead-letters"
  alarm_description   = "Co message vao DLQ: xem log DEAD_LETTER, sua mapping/du lieu roi replay (RUNBOOK muc 3)"
  namespace           = "FeedmillDemo"
  metric_name         = "DeadLetteredMessages"
  statistic           = "Sum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 1
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alerts.arn]
  ok_actions          = [aws_sns_topic.alerts.arn]
}

# Lỗi liên tục (hệ thống nguồn, RabbitMQ hoặc DB không gọi được) dù đã retry
resource "aws_cloudwatch_log_metric_filter" "errors" {
  name           = "${local.name}-errors"
  log_group_name = aws_cloudwatch_log_group.integration.name
  pattern        = "\"ERROR\""
  metric_transformation {
    name      = "ErrorLogLines"
    namespace = "FeedmillDemo"
    value     = "1"
  }
}

resource "aws_cloudwatch_metric_alarm" "errors" {
  alarm_name          = "${local.name}-sustained-errors"
  alarm_description   = "Loi lien tuc 10 phut: kiem tra ERP/tram can/RabbitMQ/DB (RUNBOOK muc 4)"
  namespace           = "FeedmillDemo"
  metric_name         = "ErrorLogLines"
  statistic           = "Sum"
  period              = 300
  evaluation_periods  = 2
  threshold           = 10
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alerts.arn]
  ok_actions          = [aws_sns_topic.alerts.arn]
}
