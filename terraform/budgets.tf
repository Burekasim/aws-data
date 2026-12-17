# Free DDoS cost tripwire.
#
# The site runs inside CloudFront's perpetual free tier (1 TB transfer + 10M
# requests/month) with Shield Standard. We can't set a hard spend cap on AWS,
# so instead we watch CloudFront spend: inside the free tier it is $0, so ANY
# real CloudFront cost means we've left the free tier (e.g. an HTTP flood), and
# the budget emails immediately. AWS Budgets email alerts need no confirmation
# and the first two budgets per account are free.
resource "aws_budgets_budget" "cloudfront_guard" {
  name         = "aws-data-cloudfront-guard"
  budget_type  = "COST"
  limit_amount = "10"
  limit_unit   = "USD"
  time_unit    = "MONTHLY"

  cost_filter {
    name   = "Service"
    values = ["Amazon CloudFront"]
  }

  # Tripwire: any CloudFront spend over $1 (i.e. past the free tier).
  notification {
    comparison_operator        = "GREATER_THAN"
    threshold                  = 1
    threshold_type             = "ABSOLUTE_VALUE"
    notification_type          = "ACTUAL"
    subscriber_email_addresses = [var.alert_email]
  }

  # Early warning: forecast to blow past the $10 monthly limit.
  notification {
    comparison_operator        = "GREATER_THAN"
    threshold                  = 100
    threshold_type             = "PERCENTAGE"
    notification_type          = "FORECASTED"
    subscriber_email_addresses = [var.alert_email]
  }
}
