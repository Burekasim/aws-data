output "bucket_name" {
  value = aws_s3_bucket.site.id
}

output "distribution_id" {
  value = aws_cloudfront_distribution.cdn.id
}

output "distribution_domain" {
  value = aws_cloudfront_distribution.cdn.domain_name
}

output "deploy_role_arn" {
  value = aws_iam_role.deploy.arn
}

output "site_url" {
  value = "https://${var.domain_name}"
}
