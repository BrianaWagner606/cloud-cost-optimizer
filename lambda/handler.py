"""
handler.py — Cloud Cost Optimizer Lambda

Runs weekly (EventBridge schedule) to:
  1. Fetch AWS Compute Optimizer recommendations (EC2, Lambda, ECS)
  2. Audit untagged resources (EC2, RDS, Lambda) missing required tags
  3. Pull Cost Explorer top-10 cost drivers for current month
  4. Write a structured JSON cost report to S3
  5. Publish a human-readable digest to SNS (weekly email)

Environment variables:
  REPORT_BUCKET      — S3 bucket for cost reports
  SNS_TOPIC_ARN      — SNS topic for weekly digest email
  REQUIRED_TAGS      — comma-separated list of required tag keys (e.g. "Project,Environment,Owner")
  COST_THRESHOLD_USD — alert if any single service cost exceeds this (default: 50)
"""

import os
import json
import logging
from datetime import datetime, timezone, date, timedelta
from collections import defaultdict

import boto3

log = logging.getLogger(__name__)
log.setLevel(logging.INFO)

REPORT_BUCKET      = os.environ["REPORT_BUCKET"]
SNS_TOPIC_ARN      = os.environ["SNS_TOPIC_ARN"]
REQUIRED_TAGS      = [t.strip() for t in os.environ.get("REQUIRED_TAGS", "Project,Environment,Owner").split(",")]
COST_THRESHOLD_USD = float(os.environ.get("COST_THRESHOLD_USD", "50"))


# ---------------------------------------------------------------------------
# 1. Compute Optimizer recommendations
# ---------------------------------------------------------------------------

def get_compute_optimizer_recommendations() -> dict:
    co = boto3.client("compute-optimizer")
    result = {"ec2": [], "lambda": [], "ecs": []}

    # EC2 instance recommendations
    try:
        paginator = co.get_paginator("get_ec2_instance_recommendations")
        for page in paginator.paginate():
            for rec in page.get("instanceRecommendations", []):
                if rec.get("finding") in ("OVER_PROVISIONED", "UNDER_PROVISIONED"):
                    current = rec.get("currentInstanceType", "")
                    opts = rec.get("recommendationOptions", [])
                    top_opt = opts[0] if opts else {}
                    result["ec2"].append({
                        "instance_id":         rec.get("instanceArn", "").split("/")[-1],
                        "current_type":        current,
                        "recommended_type":    top_opt.get("instanceType", ""),
                        "finding":             rec.get("finding", ""),
                        "estimated_savings_usd": top_opt.get("estimatedMonthlySavings", {}).get("value", 0),
                        "risk":                top_opt.get("performanceRisk", ""),
                    })
    except Exception as e:
        log.warning(f"EC2 Compute Optimizer error: {e}")

    # Lambda function recommendations
    try:
        paginator = co.get_paginator("get_lambda_function_recommendations")
        for page in paginator.paginate():
            for rec in page.get("lambdaFunctionRecommendations", []):
                if rec.get("finding") in ("OVER_PROVISIONED", "MEMORY_OVER_PROVISIONED"):
                    opts = rec.get("memorySizeRecommendationOptions", [])
                    top_opt = opts[0] if opts else {}
                    result["lambda"].append({
                        "function_name":       rec.get("functionArn", "").split(":")[-1],
                        "current_memory_mb":   rec.get("currentMemorySize", 0),
                        "recommended_memory_mb": top_opt.get("memorySize", 0),
                        "finding":             rec.get("finding", ""),
                        "estimated_savings_usd": top_opt.get("projectedUtilizationMetrics", [{}])[0].get("estimatedMonthlySavings", {}).get("value", 0),
                    })
    except Exception as e:
        log.warning(f"Lambda Compute Optimizer error: {e}")

    return result


# ---------------------------------------------------------------------------
# 2. Untagged resource audit
# ---------------------------------------------------------------------------

def audit_untagged_resources() -> dict:
    """Find EC2 instances, RDS clusters, and Lambda functions missing required tags."""
    violations = {"ec2": [], "rds": [], "lambda_fns": []}

    ec2 = boto3.client("ec2")
    rds = boto3.client("rds")
    lmb = boto3.client("lambda")

    # EC2 instances
    try:
        paginator = ec2.get_paginator("describe_instances")
        for page in paginator.paginate(Filters=[{"Name": "instance-state-name", "Values": ["running", "stopped"]}]):
            for reservation in page["Reservations"]:
                for instance in reservation["Instances"]:
                    tags = {t["Key"]: t["Value"] for t in instance.get("Tags", [])}
                    missing = [k for k in REQUIRED_TAGS if k not in tags]
                    if missing:
                        violations["ec2"].append({
                            "resource_id": instance["InstanceId"],
                            "missing_tags": missing,
                            "instance_type": instance.get("InstanceType", ""),
                        })
    except Exception as e:
        log.warning(f"EC2 tag audit error: {e}")

    # RDS clusters
    try:
        paginator = rds.get_paginator("describe_db_clusters")
        for page in paginator.paginate():
            for cluster in page["DBClusters"]:
                tags_resp = rds.list_tags_for_resource(ResourceName=cluster["DBClusterArn"])
                tags = {t["Key"]: t["Value"] for t in tags_resp.get("TagList", [])}
                missing = [k for k in REQUIRED_TAGS if k not in tags]
                if missing:
                    violations["rds"].append({
                        "resource_id": cluster["DBClusterIdentifier"],
                        "missing_tags": missing,
                    })
    except Exception as e:
        log.warning(f"RDS tag audit error: {e}")

    # Lambda functions
    try:
        paginator = lmb.get_paginator("list_functions")
        for page in paginator.paginate():
            for fn in page["Functions"]:
                tags_resp = lmb.list_tags(Resource=fn["FunctionArn"])
                tags = tags_resp.get("Tags", {})
                missing = [k for k in REQUIRED_TAGS if k not in tags]
                if missing:
                    violations["lambda_fns"].append({
                        "resource_id": fn["FunctionName"],
                        "missing_tags": missing,
                    })
    except Exception as e:
        log.warning(f"Lambda tag audit error: {e}")

    return violations


# ---------------------------------------------------------------------------
# 3. Cost Explorer — top cost drivers
# ---------------------------------------------------------------------------

def get_top_cost_drivers(top_n: int = 10) -> list[dict]:
    """Return the top N services by cost for the current month-to-date."""
    ce = boto3.client("ce")
    today = date.today()
    start = today.replace(day=1).isoformat()
    end   = today.isoformat()

    if start == end:
        # First day of month — go back to previous month
        prev = today.replace(day=1) - timedelta(days=1)
        start = prev.replace(day=1).isoformat()
        end   = prev.isoformat()

    try:
        response = ce.get_cost_and_usage(
            TimePeriod={"Start": start, "End": end},
            Granularity="MONTHLY",
            Metrics=["UnblendedCost"],
            GroupBy=[{"Type": "DIMENSION", "Key": "SERVICE"}],
        )
    except Exception as e:
        log.warning(f"Cost Explorer error: {e}")
        return []

    results = []
    for group in response.get("ResultsByTime", [{}])[0].get("Groups", []):
        service = group["Keys"][0]
        amount  = float(group["Metrics"]["UnblendedCost"]["Amount"])
        if amount > 0:
            results.append({"service": service, "cost_usd": round(amount, 4)})

    results.sort(key=lambda x: x["cost_usd"], reverse=True)
    return results[:top_n]


# ---------------------------------------------------------------------------
# 4. S3 report writer
# ---------------------------------------------------------------------------

def write_report(report: dict) -> str:
    s3 = boto3.client("s3")
    now = datetime.now(timezone.utc)
    key = f"reports/{now.strftime('%Y/%m/%d')}/cost-report-{now.strftime('%H%M%S')}.json"
    s3.put_object(
        Bucket=REPORT_BUCKET,
        Key=key,
        Body=json.dumps(report, indent=2, default=str).encode("utf-8"),
        ContentType="application/json",
    )
    log.info(f"Report written to s3://{REPORT_BUCKET}/{key}")
    return key


# ---------------------------------------------------------------------------
# 5. SNS digest publisher
# ---------------------------------------------------------------------------

def build_digest(report: dict) -> str:
    co  = report.get("compute_optimizer", {})
    tags = report.get("untagged_resources", {})
    costs = report.get("top_cost_drivers", [])

    ec2_savings = sum(r.get("estimated_savings_usd", 0) for r in co.get("ec2", []))
    lmb_savings = sum(r.get("estimated_savings_usd", 0) for r in co.get("lambda", []))
    total_savings = ec2_savings + lmb_savings

    untagged_count = (
        len(tags.get("ec2", [])) +
        len(tags.get("rds", [])) +
        len(tags.get("lambda_fns", []))
    )

    top3_costs = "\n".join(
        f"  {i+1}. {c['service']}: ${c['cost_usd']:.2f}"
        for i, c in enumerate(costs[:3])
    )

    high_cost_alerts = [c for c in costs if c["cost_usd"] > COST_THRESHOLD_USD]
    alert_lines = "\n".join(f"  ⚠ {c['service']}: ${c['cost_usd']:.2f}" for c in high_cost_alerts)

    return f"""
╔══════════════════════════════════════════════════════╗
  AWS WEEKLY COST OPTIMIZATION REPORT
  {datetime.now(timezone.utc).strftime('%Y-%m-%d')}
╚══════════════════════════════════════════════════════╝

SAVINGS OPPORTUNITIES
  EC2 rightsizing:    {len(co.get('ec2', []))} recommendations  (~${ec2_savings:.2f}/mo potential)
  Lambda rightsizing: {len(co.get('lambda', []))} recommendations (~${lmb_savings:.2f}/mo potential)
  Total potential:    ~${total_savings:.2f}/month

TAGGING COMPLIANCE
  Untagged resources: {untagged_count} (EC2: {len(tags.get('ec2', []))}, RDS: {len(tags.get('rds', []))}, Lambda: {len(tags.get('lambda_fns', []))})
  Required tags: {', '.join(REQUIRED_TAGS)}

TOP 3 COST DRIVERS (MTD)
{top3_costs if top3_costs else '  No cost data available'}

{"HIGH COST ALERTS (> $" + str(int(COST_THRESHOLD_USD)) + "/mo)" if high_cost_alerts else ""}
{alert_lines}

Full report written to S3: s3://{REPORT_BUCKET}/reports/
""".strip()


def publish_digest(digest: str) -> None:
    sns = boto3.client("sns")
    sns.publish(
        TopicArn=SNS_TOPIC_ARN,
        Subject=f"AWS Weekly Cost Report — {date.today().isoformat()}",
        Message=digest,
    )
    log.info("SNS digest published")


# ---------------------------------------------------------------------------
# Lambda handler
# ---------------------------------------------------------------------------

def handler(event, context):
    log.info("Cloud Cost Optimizer run started")

    compute_recs = get_compute_optimizer_recommendations()
    untagged     = audit_untagged_resources()
    cost_drivers = get_top_cost_drivers()

    report = {
        "generated_at":        datetime.now(timezone.utc).isoformat(),
        "compute_optimizer":   compute_recs,
        "untagged_resources":  untagged,
        "top_cost_drivers":    cost_drivers,
        "required_tags":       REQUIRED_TAGS,
        "cost_threshold_usd":  COST_THRESHOLD_USD,
    }

    s3_key = write_report(report)
    digest  = build_digest(report)
    publish_digest(digest)

    log.info("Cloud Cost Optimizer run complete")
    return {"statusCode": 200, "report_s3_key": s3_key}
