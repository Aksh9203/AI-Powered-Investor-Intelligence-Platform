# AWS mode setup

This guide deploys `infra/template.yaml` into your own AWS account in `us-east-1`. You run every step yourself. No `cfn-lint` run of the template is recorded, CI does not run `cfn-lint`, and the template has not been deployed or tested on a real account yet.

The stack does not create the S3 bucket, the ECR repository, or the laptop's IAM user. You create those first (see below) and pass their names in as template parameters. No Amazon RDS instance, VPC configuration, or database auto-stop schedule is required—AWS mode stores tasks, structured financial metrics, and document chunk embeddings in Amazon DynamoDB (`PAY_PER_REQUEST`). The stack adds:

- three on-demand DynamoDB tables (`TasksTable` for task status with 30-day TTL, `MetricsTable` for extracted KPIs, and `ChunksTable` for document chunks and binary `float32` embeddings);
- four worker Lambdas (`Parse`, `Extract`, `Embed`, `Save`), all from one worker image;
- the Step Functions state machine from `infra/statemachine.asl.json`;
- `AppPolicy` for the laptop user, and a GitHub OIDC role that can push to the ECR repository.

You need AWS CLI v2 signed in as an admin of the account, Docker, and a bash shell (Git Bash or WSL on Windows). Never paste a key, password, or secret into a file in this repository.

## Prerequisites you create first

Choose your own S3 bucket name, since bucket names are global, and use your own GitHub repository; the guide writes them as `<your-bucket>` and `<owner>/<repo>`. The ECR repository name must match the `ECR_REPOSITORY` repository variable that CI pushes to, which defaults to `investor-intelligence`. Create everything in `us-east-1`.

| What you create | Name used in this guide | Where the name goes |
|---|---|---|
| An S3 bucket | `<your-bucket>` | `ExistingBucketName`, the `package` command in step 3, and `S3_BUCKET_NAME` in step 5 |
| A private ECR repository | `investor-intelligence` | `EcrRepositoryName`, and `REPO` in step 2 |
| An IAM user with an access key, which the app on your laptop signs in as | "the laptop user" | no parameter; step 4 attaches `AppPolicy` to it |
| Your GitHub repository, as `owner/name` | `<owner>/<repo>` | `GitHubRepository` |

Note: an access key that has ever sat in `.env`, a chat, or a screenshot counts as leaked. Before you start, create a new access key for the laptop user (IAM console > **Users** > the user > **Security credentials** > **Create access key** > **Command Line Interface (CLI)**), then deactivate and delete the old one. Step 4 stores the new key in a named profile. If an old key is also a GitHub Actions secret, CI's image push stops working until you replace that secret or move CI to the `GitHubRoleArn` role from step 3.

## 1. Store the Gemini API key in SSM

Systems Manager console > **Parameter Store** > **Create parameter**:

- **Name**: `/investor-intel/gemini-api-key`
- **Tier**: Standard (free)
- **Type**: SecureString, **KMS key source**: My current account, `alias/aws/ssm` (the default)
- **Value**: your Gemini API key from Google AI Studio

`Extract` and `Embed` read it at cold start. The template grants `Parse`, `Extract`, and `Embed` read access to only this one parameter. `Parse` is granted it but does not use it. `Save` never calls SSM or Gemini.

## 2. Push the worker image

Run these from the repository root. Lambda runs the image on `x86_64`. `--provenance=false` keeps buildx from adding an attestation manifest, which Lambda rejects.

```bash
ACCOUNT=$(aws sts get-caller-identity --query Account --output text)
REPO=$ACCOUNT.dkr.ecr.us-east-1.amazonaws.com/investor-intelligence
TAG=worker-$(git rev-parse --short HEAD)
aws ecr get-login-password --region us-east-1 | docker login --username AWS --password-stdin $ACCOUNT.dkr.ecr.us-east-1.amazonaws.com
docker build -f dockerfile --target worker --platform linux/amd64 --provenance=false -t $REPO:$TAG .
docker push $REPO:$TAG
echo $TAG
```

Keep the printed tag for `WorkerImageTag`.

## 3. Package and deploy the stack

`package` uploads `infra/statemachine.asl.json` to the bucket under `cfn/` and writes `packaged.yaml` with the S3 location filled in:

```bash
aws cloudformation package --template-file infra/template.yaml --s3-bucket <your-bucket> --s3-prefix cfn --output-template-file packaged.yaml
```

Set `CreateGitHubOidcProvider` to `false` if IAM console > **Identity providers** already lists `token.actions.githubusercontent.com`, and `true` otherwise.

Deploy, with your values in place of the `<...>` parts and any names you changed:

```bash
aws cloudformation deploy --template-file packaged.yaml --stack-name investor-intelligence --capabilities CAPABILITY_IAM --parameter-overrides \
  ExistingBucketName=<your-bucket> \
  EcrRepositoryName=investor-intelligence \
  WorkerImageTag=<worker-tag> \
  GeminiApiKeyParamName=/investor-intel/gemini-api-key \
  GitHubRepository=<owner>/<repo> \
  CreateGitHubOidcProvider=<true-or-false>
```

`packaged.yaml` holds no secrets, but it is a build output, so delete it after the deploy. Print the stack outputs:

```bash
aws cloudformation describe-stacks --stack-name investor-intelligence --query "Stacks[0].Outputs" --output table
```

To ship a new worker image later, push it as in step 2 and run the same `deploy` with the new `WorkerImageTag`.

## 4. Give the laptop user only AppPolicy, and move its keys into a profile

1. IAM console > **Users** > the laptop user > **Permissions** > **Add permissions** > **Attach policies directly**. Search for `AppPolicy` (the name contains the stack name and `AppPolicy`; the `AppPolicyArn` output names it exactly), check it, then **Add permissions**.
2. On the same tab, remove every other policy the user has.
3. Store the laptop user's new access key (see the note before step 1) in a named profile, so it never sits in `.env`:

```bash
aws configure --profile investor-intelligence
```

Enter the key ID, the secret, region `us-east-1`, and output `json`.

`AppPolicy` allows only: `s3:PutObject` on `raw_reports/*` in the bucket, `states:StartExecution` on the state machine, DynamoDB `PutItem`, `GetItem`, and `UpdateItem` on `TasksTable`, DynamoDB `GetItem`, `PutItem`, `Scan`, and `DescribeTable` on `MetricsTable`, and DynamoDB `Query`, `Scan`, `PutItem`, `DeleteItem`, `BatchWriteItem`, and `DescribeTable` on `ChunksTable`.

For GitHub Actions, the `GitHubRoleArn` output is the role that CI on `main` can assume to push images. Wiring CI to it is a separate change.

## 5. Set `.env`

```
STEP_FUNCTIONS_STATE_MACHINE_ARN=<StateMachineArn output>
DYNAMODB_TASKS_TABLE=<TasksTableName output>
DYNAMODB_METRICS_TABLE=<MetricsTableName output>
DYNAMODB_CHUNKS_TABLE=<ChunksTableName output>
S3_BUCKET_NAME=<your-bucket>
AWS_REGION=us-east-1
AWS_PROFILE=investor-intelligence
```

Delete the `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY` lines. The app uses explicit keys when they are set and the profile otherwise. `DATABASE_URL` is unused when the DynamoDB table variables above are set.

## 6. Add a $5 budget

Billing and Cost Management console > **Budgets** > **Create budget** > **Use a template** > **Monthly cost budget**. Set the amount to `5.00`, add your email, and **Create budget**. The first two budgets in an account are free.

## 7. Optional: expire the work files after 7 days

Each upload leaves intermediate JSON under `work/<task_id>/`. To delete it automatically: S3 console > `<your-bucket>` > **Management** > **Create lifecycle rule**. Name it `expire-work`, choose **Limit the scope**, prefix `work/`, check **Expire current versions of objects**, enter `7` days, then **Create rule**.

## 8. Smoke test

1. Start the app with the new `.env`: `uvicorn backend.app:app --port 8000`.
2. Check `http://localhost:8000/health`—`database_connected` should be `true` (DynamoDB tables reachable).
3. Open `http://localhost:8000` and upload a 10-K PDF.
4. Watch the status move through `parsing`, `extracting_kpis`, `chunking_embedding`, and `saving_database` to `completed`. Embedding a long filing can take several minutes because of Gemini rate limits.
5. Step Functions console > the state machine whose name starts with `IngestionStateMachine` > **Executions** shows each run's graph. If a run fails, the task's message gives the reason, and each function's log group in CloudWatch holds its logs for 7 days.

## 9. Teardown (and removing an old RDS instance)

1. Detach `AppPolicy` from the laptop user (IAM > **Users** > the user > **Permissions** > **Remove**). CloudFormation cannot delete a policy that is still attached.
2. Delete the stack. This removes the DynamoDB tables, functions, log groups, state machine, roles, and, if the stack created it, the OIDC provider:

```bash
aws cloudformation delete-stack --stack-name investor-intelligence
```

3. Optional: delete the `cfn/` and `work/` prefixes in the bucket and old `worker-*` images in ECR.
4. If you previously created an Amazon RDS PostgreSQL instance (e.g. `investor-intelligence-db`), delete it in the RDS console (**Databases** > select instance > **Actions** > **Delete**; uncheck automated backups if you no longer want storage charges) so you stop paying for RDS compute, public IPv4, and gp2 storage.

The bucket and the ECR repository belong to you, not the stack, so they stay.

## Cost estimate

These numbers are estimates from `us-east-1` list prices, not measurements. With RDS removed, there are no always-on hourly compute, public IPv4, or provisioned database storage charges:

| Service | Pricing model | Typical personal use (a few dozen filings/month) |
|---|---|---|
| DynamoDB (`TasksTable`, `MetricsTable`, `ChunksTable`) | On-demand (`PAY_PER_REQUEST`), 25 GB free storage tier | ~$0.00–$0.10/month (each 10-K is ~2–4 MB of chunks; reads/writes cost fractions of a cent) |
| Lambda + Step Functions | Per invocation / state transition (~12 transitions per upload) | Inside always-free tier ($0) |
| SSM Standard Parameter | Free | $0 |
| S3 | Storage + requests | Pennies ($0.01–$0.05/month) |
| ECR | $0.10/GB-month of images | ~$0.10–$0.30/month |
| **Total** | | **Under $0.50/month (idle cost ~$0.10–$0.30 for ECR image storage)** |

Trade-off: DynamoDB has no native vector index, so AWS-mode similarity search scans matching chunks from `ChunksTable` and computes cosine distance in Python. That stays fast and practically free for dozens of filings (a few thousand chunks), but is not meant for hundreds of thousands of chunks.
