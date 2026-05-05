# cloud-cost-optimizer

A serverless **FinOps automation tool** that runs weekly via EventBridge, auditing your AWS account for cost savings opportunities and tagging compliance — then emails a digest report.

---

## What It Does

Every Monday at 8am UTC, a Lambda function:

1. **Compute Optimizer** — fetches EC2 and Lambda rightsizing recommendations, estimating monthly savings per resource
2. **Tag compliance audit** — finds EC2, RDS, and Lambda resources missing required tags (configurable: `Project`, `Environment`, `Owner`)
3. **Cost Explorer** — identifies top-10 cost drivers for the current month, flags any service exceeding a cost threshold
4. **S3 report** — writes a structured JSON report to `s3://bucket/reports/YYYY/MM/DD/`
5. **SNS digest** — emails a human-readable weekly summary with savings opportunities, compliance violations, and cost alerts

---

## Sample Email Digest

```
╔══════════════════════════════════════════════════════╗
  AWS WEEKLY COST OPTIMIZATION REPORT
  2026-05-04
╚══════════════════════════════════════════════════════╝

SAVINGS OPPORTUNITIES
  EC2 rightsizing:    3 recommendations  (~$47.20/mo potential)
  Lambda rightsizing: 8 recommendations (~$12.40/mo potential)
  Total potential:    ~$59.60/month

TAGGING COMPLIANCE
  Untagged resources: 12 (EC2: 5, RDS: 2, Lambda: 5)
  Required tags: Project, Environment, Owner

TOP 3 COST DRIVERS (MTD)
  1. Amazon EC2: $182.40
  2. Amazon RDS: $94.20
  3. AWS Lambda: $3.10

HIGH COST ALERTS (> $50/mo)
  ⚠ Amazon EC2: $182.40
  ⚠ Amazon RDS: $94.20
```

---

## Stack

| Layer | Technology |
|---|---|
| Compute | Lambda (Python 3.12) |
| Schedule | EventBridge (cron, weekly) |
| Cost data | AWS Cost Explorer API |
| Recommendations | AWS Compute Optimizer API |
| Tag audit | EC2 / RDS / Lambda describe APIs |
| Reports | S3 (JSON, 1-year retention) |
| Alerting | SNS email subscription |
| IaC | Terraform |

---

## Deployment

```bash
cd terraform/
terraform init
terraform apply \
  -var="alert_email=your@email.com" \
  -var="required_tags=Project,Environment,Owner,CostCenter" \
  -var="cost_threshold_usd=100"
```

### Manual trigger (test without waiting for Monday)
```bash
aws lambda invoke \
  --function-name $(terraform output -raw lambda_function_name) \
  --payload '{}' \
  response.json
cat response.json
```

---

## Architecture Decisions

- **Compute Optimizer must be enabled** — it takes 24–48 hours after enabling to generate recommendations. Enable it in the AWS Console under Compute Optimizer before deploying.
- **Cost Explorer has 24-hour data lag** — costs from today won't appear; the report shows month-to-date up to yesterday.
- **Read-only IAM policy** — the Lambda has zero write permissions to EC2/RDS/Lambda. It audits only, never modifies resources.
- **S3 report as JSON** — structured output means you can query historical reports with Athena for trend analysis over time.
