# aws-data

Side-by-side **Amazon EC2, RDS/Aurora and ElastiCache** pricing across every region and
purchasing option (On-Demand, Reserved 1/3yr × No/Partial/All Upfront, EC2 Savings Plans),
plus a natural-language **price question box** — all in one static page.

**Live:** https://aws-data.avi.co.il

Merges the data model of two sibling tools (EC2Data / RDSInfo) into a single three-panel view.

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
| `ec2/` | Embedded **EC2Data** app (`ec2/index.html` + `ec2/data/<region>.json`). EC2 pricing. |
| `rds/` | Embedded **RDSInfo** app (`rds/index.html` + `rds/data/<region>.json`). RDS + Aurora + ElastiCache. |
| `extract_ec2.py`, `extract_rds.py` | Pure-stdlib transformers: raw AWS pricing JSON -> compact per-region files. |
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

Data model derived from the EC2Data / RDSInfo tools. Not affiliated with AWS.
