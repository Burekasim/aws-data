# aws-data

Side-by-side **Amazon EC2, RDS/Aurora and ElastiCache** pricing across every region and
purchasing option (On-Demand, Reserved 1/3yr × No/Partial/All Upfront, EC2 Savings Plans),
plus a natural-language **price question box** — all in one static page.

**Live:** https://aws-data.avi.co.il

A single page with a service tab bar over per-region pricing data.

## How it works

- **100% static.** One `index.html` + per-region JSON under `data/ec2/` and `data/rds/`
  (RDS files also carry ElastiCache rows). Served from S3 behind CloudFront. No backend.
- **The Ask box runs in the browser.** A deterministic parser extracts instance type,
  region (names like "Ireland" or codes like `eu-west-1`), and purchasing options from the
  question, looks the numbers up in the already-loaded JSON, and computes the answer.
  Example: *"price difference for m5.xlarge on-demand vs 3yr full upfront in Ireland"*.
- **Pricing is refreshed offline** by a scheduled GitHub Actions pipeline (weekly) that pulls
  from the AWS Price List API and redeploys.

## Layout

| Path | What |
|------|------|
| `index.html` | Shell: service tab bar (EC2 / RDS / ElastiCache) + Ask box; embeds the apps below. |
| `ec2/` | EC2 pricing app (`ec2/index.html` + `ec2/data/<region>.json`). |
| `rds/` | RDS + Aurora + ElastiCache pricing app (`rds/index.html` + `rds/data/<region>.json`). |
| `extract_ec2.py`, `extract_rds.py` | Pure-stdlib transformers: raw AWS pricing JSON -> compact per-region files. |
| `extract_fargate.py` | Builds `ec2/data/fargate.json` (all regions) for the instance popup's **Compare Fargate** tab: On-Demand from the Price List API, 1/3-yr Compute Savings Plan rates from the Savings Plans API, Spot from the public Fargate Spot price JSON. Needs `boto3`. |
| `terraform/` | S3 + CloudFront + ACM + Route53 + the GitHub OIDC deploy role. |
| `.github/workflows/update-and-deploy.yml` | Weekly pricing refresh + deploy. |

## Infrastructure (Terraform)

```
cd terraform
terraform init
terraform apply        # creates bucket, CloudFront, ACM (DNS-validated), Route53 alias, OIDC deploy role
```

Outputs: `bucket_name`, `distribution_id`, `deploy_role_arn`, `site_url`.

## CI/CD

The workflow assumes an AWS role via GitHub OIDC — **no access keys are stored**. Account-specific
values are repo **secrets**:

| Secret | Value |
|--------|-------|
| `AWS_ROLE_ARN` | `terraform output deploy_role_arn` |
| `S3_BUCKET` | `terraform output bucket_name` |
| `CLOUDFRONT_DISTRIBUTION_ID` | `terraform output distribution_id` |

- **push to `main`** (touching `index.html`) → deploys committed data + html only.
- **weekly schedule / manual dispatch** → full pricing pull (one job per region) → deploy.

## Credits

Not affiliated with AWS.
