variable "domain_name" {
  type    = string
  default = "aws-data.avi.co.il"
}

variable "hosted_zone_id" {
  type        = string
  description = "Route 53 hosted zone ID for the domain. Set in terraform.tfvars (gitignored) or via TF_VAR_hosted_zone_id."
}

variable "github_repo" {
  type        = string
  default     = "Burekasim/aws-data"
  description = "owner/repo allowed to assume the deploy role via GitHub OIDC."
}

variable "alert_email" {
  type        = string
  description = "Email for CloudFront cost-guard budget alerts. Set in terraform.tfvars (gitignored) or via TF_VAR_alert_email. Kept out of the public repo."
}
