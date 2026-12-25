# Copied into infra/ by scripts/e2e.py. Terraform merges *_override.tf files into the configuration.

provider "aws" {
  access_key                  = "test"
  secret_key                  = "test"
  s3_use_path_style           = true
  skip_credentials_validation = true
  skip_metadata_api_check     = true
  default_tags {} # LocalStack 4.14 cannot describe an alarm that has tags
}