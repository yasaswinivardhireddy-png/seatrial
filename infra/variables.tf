variable "name" {
  description = "Prefix for the names of all resources"
  type        = string
  default     = "seatrial"
}

variable "region" {
  type    = string
  default = "ap-south-2" # Hyderabad
}

variable "bucket" {
  description = "Name of the bucket (default: the prefix and the account number)"
  type        = string
  default     = null
}

variable "main_branch" {
  description = "Branch whose traced builds are used to select tests"
  type        = string
  default     = "main"
}

variable "github_repository" {
  description = "Repository whose workflows may send reports and ask the gate, such as octocat/hello"
  type        = string
  default     = null
}

variable "create_github_provider" {
  description = "Set to false if the account already trusts GitHub Actions"
  type        = bool
  default     = true
}

variable "gate_alarms" {
  description = "Nothing is released while one of these CloudWatch alarms is firing"
  type        = list(string)
  default     = []
}

variable "alert_email" {
  type    = string
  default = null
}

variable "judge_schedule" {
  type    = string
  default = "rate(5 minutes)"
}

variable "redrive_schedule" {
  type    = string
  default = "rate(30 minutes)"
}

variable "ingest_timeout" {
  type    = number
  default = 60
}

variable "retry_after" {
  description = "Seconds until SQS delivers a failed report again; AWS advises 6 times the function's timeout"
  type        = number
  default     = 360
}

variable "architecture" {
  type    = string
  default = "arm64"
}

variable "require_tls" {
  description = "Set to false only for an emulator without TLS"
  type        = bool
  default     = true
}

variable "force_destroy" {
  description = "Lets `terraform destroy` delete a bucket that still has reports"
  type        = bool
  default     = false
}
