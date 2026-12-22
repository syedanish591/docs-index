# Deploying the demo to AWS

Everything here is in `ap-south-1` (Mumbai). Nothing is deployed until you run these steps; none
of them needs the root account or a key pasted anywhere but your own terminal.

## 0. Sign in to the AWS CLI without root keys

Preferred: IAM Identity Center (SSO), short-lived credentials.

1. In the AWS console (signed in as a normal admin user, not root), open **IAM Identity Center**,
   enable it, create a user for yourself and assign it the `AdministratorAccess` permission set on
   your account (you can drop it back to a smaller set after step 2).
2. `aws configure sso` and follow the prompts (use the start URL from the Identity Center page,
   region `ap-south-1`, profile name `docs-index`).
3. `aws sso login --profile docs-index`, then `export AWS_PROFILE=docs-index AWS_REGION=ap-south-1`
   and check `aws sts get-caller-identity` shows your user (not `root`).

An IAM user with an access key also works if it is not the root user, but the key is long-lived:
prefer SSO, and delete unused keys.

## 1. One-time bootstrap (OIDC role, artifact bucket, budget)

```
aws cloudformation deploy --stack-name docs-index-demo-bootstrap \
  --template-file infra/bootstrap.yaml --capabilities CAPABILITY_NAMED_IAM \
  --parameter-overrides AlertEmail=you@example.com CreateOidcProvider=true
aws cloudformation describe-stacks --stack-name docs-index-demo-bootstrap \
  --query "Stacks[0].Outputs" --output table
```

If the account already has a GitHub OIDC provider, pass `CreateOidcProvider=false`. Confirm the
subscription email that SNS and Budgets send you.

## 2. Put the keys into SSM (they never enter chat, git or GitHub)

Run each line yourself; `read -rs` keeps the key out of your shell history and the screen.

```
read -rs -p "Gemini key: " K && aws ssm put-parameter --name /docs-index-demo/gemini-api-key \
  --type SecureString --tier Standard --value "$K" && unset K; echo
read -rs -p "Groq key: " K && aws ssm put-parameter --name /docs-index-demo/groq-api-key \
  --type SecureString --tier Standard --value "$K" && unset K; echo
aws ssm put-parameter --name /docs-index-demo/visitor-salt --type SecureString --tier Standard \
  --value "$(openssl rand -hex 24)"
```

## 3. Connect GitHub

In the repository settings (Settings, Secrets and variables, Actions):

| Kind | Name | Value |
|---|---|---|
| Variable | `AWS_DEPLOY_ROLE_ARN` | `DeployRoleArn` from step 1 |
| Variable | `SAM_ARTIFACTS_BUCKET` | `ArtifactsBucket` from step 1 |
| Variable | `BOUNDARY_POLICY_ARN` | `BoundaryPolicyArn` from step 1 |
| Secret | `ALERT_EMAIL` | the address that gets the traffic alarm |
| Variable | `DEMO_URL` | the function URL, after the first deploy |

With the GitHub CLI: `gh variable set AWS_DEPLOY_ROLE_ARN --body <arn>` (same for the others) and
`gh secret set ALERT_EMAIL` (it prompts for the value).

## 4. Deploy

Merging to `main` runs `.github/workflows/deploy.yml`: build, deploy, smoke test. The first deploy
can also be done by hand with `scripts/build_lambda.sh` and `sam deploy` (see the workflow for the
exact arguments).

## Operating it

- Logs: `aws logs tail /aws/lambda/docs-index-demo --follow` (7-day retention).
- If the traffic alarm trips, the function answers every call with a throttle error until you run:
  `aws lambda delete-function-concurrency --function-name docs-index-demo`
- Change a limit without a deploy: edit the function's environment (`LIMIT_VISITOR_ANSWERS`,
  `LIMIT_GLOBAL_ANSWERS`, `LIMIT_VISITOR_REQUESTS`, `LIMIT_GLOBAL_REQUESTS`) in `template.yaml`.
- Take it down: `aws cloudformation delete-stack --stack-name docs-index-demo`.
