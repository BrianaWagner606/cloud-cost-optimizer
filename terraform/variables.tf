variable "aws_region"         { default = "us-east-1" }
variable "environment"        { default = "dev" }
variable "project_name"       { default = "cost-optimizer" }
variable "alert_email"        { description = "Email for weekly cost digest" }
variable "required_tags"      { default = "Project,Environment,Owner" }
variable "cost_threshold_usd" { default = "50" }
variable "schedule"           { default = "cron(0 8 ? * MON *)" }  # every Monday 8am UTC
