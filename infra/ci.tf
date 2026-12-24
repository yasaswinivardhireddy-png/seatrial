# GitHub Actions gets short-lived credentials for this role, so no AWS key is stored on GitHub.

resource "aws_iam_openid_connect_provider" "github" {
  count          = var.github_repository != null && var.create_github_provider ? 1 : 0
  url            = "https://token.actions.githubusercontent.com"
  client_id_list = ["sts.amazonaws.com"]
}

data "aws_iam_policy_document" "ci_trust" {
  count = var.github_repository == null ? 0 : 1
  statement {
    actions = ["sts:AssumeRoleWithWebIdentity"]
    principals {
      type        = "Federated"
      identifiers = ["arn:aws:iam::${data.aws_caller_identity.current.account_id}:oidc-provider/token.actions.githubusercontent.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "token.actions.githubusercontent.com:aud"
      values   = ["sts.amazonaws.com"]
    }
    condition {
      test     = "StringLike"
      variable = "token.actions.githubusercontent.com:sub"
      values   = ["repo:${var.github_repository}:*"]
    }
  }
}

data "aws_iam_policy_document" "ci" {
  statement {
    actions   = ["s3:PutObject"]
    resources = ["${local.bucket_arn}/reports/*"]
  }
  statement {
    actions   = ["s3:GetObject", "s3:GetObjectVersion"]
    resources = ["${local.bucket_arn}/state/*"]
  }
  statement {
    actions   = ["lambda:InvokeFunction"]
    resources = [aws_lambda_function.all["gate"].arn]
  }
}

resource "aws_iam_role" "ci" {
  count              = var.github_repository == null ? 0 : 1
  name               = "${var.name}-ci"
  assume_role_policy = data.aws_iam_policy_document.ci_trust[0].json
}

resource "aws_iam_role_policy" "ci" {
  count  = var.github_repository == null ? 0 : 1
  role   = aws_iam_role.ci[0].id
  policy = data.aws_iam_policy_document.ci.json
}
