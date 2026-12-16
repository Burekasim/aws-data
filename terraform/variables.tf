variable "domain_name" {
  type    = string
  default = "aws-data.avi.co.il"
}

variable "hosted_zone_id" {
  type    = string
  default = "REDACTED-ZONE-ID" # avi.co.il
}

variable "github_repo" {
  type        = string
  default     = "Burekasim/aws-data"
  description = "owner/repo allowed to assume the deploy role via GitHub OIDC."
}
