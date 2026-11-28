# AWS mode setup

This guide deploys `infra/template.yaml` into your own AWS account in `us-east-1`. You run every step yourself. No `cfn-lint` run of the template is recorded, CI does not run `cfn-lint`, and the template has not been deployed or tested on a real account yet.

The stack does not create the bucket, the ECR repository, the database or the laptop's IAM user. You create those first (see below) and pass their names in as template parameters. The stack adds:

- a DynamoDB table for task status;
- four worker Lambdas (Parse, Extract, Embed, Save) and an auto-stop Lambda, all from one worker image;
- the Step Functions state machine from `infra/statemachine.asl.json`;
- a free S3 gateway endpoint so that Save, which runs in the RDS VPC with no internet, can reach S3;
- an hourly EventBridge Scheduler schedule that stops the database after 60 idle minutes;
- `AppPolicy` for the laptop user, and a GitHub OIDC role that can push to the ECR repository.

You need AWS CLI v2 signed in as an admin of the account, Docker, and a bash shell (Git Bash or WSL on Windows). Never paste a key, password or database URL into a file in this repository.

## Prerequisites you create first

Choose your own S3 bucket name, since bucket names are global, and use your own GitHub repository; the guide writes them as `<your-bucket>` and `<owner>/<repo>`. The other names are suggestions that you can keep or change, as long as you pass the same names as the parameters in step 5. The ECR repository name must match the `ECR_REPOSITORY` repository variable that CI pushes to, which defaults to `investor-intelligence`. Create everything in `us-east-1`.

| What you create | Name used in this guide | Where the name goes |
|---|---|---|
| An S3 bucket | `<your-bucket>` | `ExistingBucketName`, the `package` command in step 5, and `S3_BUCKET_NAME` in step 7 |
| A private ECR repository | `investor-intelligence` | `EcrRepositoryName`, and `REPO` in step 4 |
| An Amazon RDS for PostgreSQL instance whose engine version offers the `vector` extension, publicly accessible, with a security group that allows inbound 5432 from your IP address and from the group itself | `investor-intelligence-db` | `RdsInstanceId`, and its network ids in step 2 |
| The database URL for that instance, ending in `?sslmode=require` | none | `DatabaseUrl` in step 5, and `DATABASE_URL` in step 7 |
| An IAM user with an access key, which the app on your laptop signs in as | "the laptop user" | no parameter; step 6 attaches `AppPolicy` to it |
| Your GitHub repository, as `owner/name` | `<owner>/<repo>` | `GitHubRepository` |

The Save Lambda attaches the RDS security group to reach the database, which is why that group must allow inbound 5432 from itself. A VPC's default security group allows all inbound traffic from itself.

To enable `vector` and create the tables, run `python backend/database/create_table.py` once from your machine with `DATABASE_URL` set to the instance's URL.

`ExistingBucketName`, `EcrRepositoryName`, `RdsInstanceId`, `GeminiApiKeyParamName` and `GitHubRepository` have defaults in the template that match the owner's names. Pass your own values for them.

Note: an access key that has ever sat in `.env`, a chat or a screenshot counts as leaked. Before you start, create a new access key for the laptop user (IAM console > **Users** > the user > **Security credentials** > **Create access key** > **Command Line Interface (CLI)**), then deactivate and delete the old one. Step 6 stores the new key in a named profile. If an old key is also a GitHub Actions secret, CI's image push stops working until you replace that secret or move CI to the `GitHubRoleArn` role from step 5.

## 1. Free RDS changes that keep the bill down

RDS console > **Databases** > your instance (`investor-intelligence-db` in this guide) > **Modify**:

1. **Monitoring**: clear **Enable Enhanced Monitoring**. It bills CloudWatch Logs.
2. **Storage autoscaling**: set **Maximum storage threshold** to `25` GiB.
3. **Deletion protection**: check **Enable deletion protection**.
4. **Continue** > **Apply immediately** > **Modify DB instance**.

While you are there, check the **Connectivity & security** tab: **Publicly accessible** is `Yes`, and the security group allows inbound 5432 from your own IP address and from the group itself, and from nothing else.

## 2. Find the network ids

The template needs the RDS instance's VPC id, subnet ids, security group id and route table ids. This one command prints the first three:

```bash
aws rds describe-db-instances --db-instance-identifier investor-intelligence-db --query "DBInstances[0].[DBSubnetGroup.VpcId, DBSubnetGroup.Subnets[].SubnetIdentifier, VpcSecurityGroups[].VpcSecurityGroupId]"
```

In the console, the same values are on RDS > `investor-intelligence-db` > **Connectivity & security** (**VPC**, **Subnets**, **VPC security groups**).

Then list the VPC's route tables, using the VPC id from above:

```bash
aws ec2 describe-route-tables --filters Name=vpc-id,Values=<vpc-id> --query "RouteTables[].RouteTableId" --output text
```

Use two or three of the subnet ids for `SaveSubnetIds`. Lambda does not support every Availability Zone. If the deploy fails because of a subnet's zone, drop that subnet and deploy again.

Check VPC console > **Endpoints** for an existing S3 gateway endpoint in this VPC. If one already serves these route tables, the stack's endpoint fails to create. Delete the old endpoint first, but only if nothing else uses it.

## 3. Store the Gemini API key in SSM

Systems Manager console > **Parameter Store** > **Create parameter**:

- **Name**: `/investor-intel/gemini-api-key`
- **Tier**: Standard (free)
- **Type**: SecureString, **KMS key source**: My current account, `alias/aws/ssm` (the default)
- **Value**: your Gemini API key from Google AI Studio

Extract and Embed read it at cold start. The template grants Parse, Extract and Embed read access to only this one parameter. Parse is granted it but does not use it.

## 4. Push the worker image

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

## 5. Package and deploy the stack

`package` uploads `infra/statemachine.asl.json` to the bucket under `cfn/` and writes `packaged.yaml` with the S3 location filled in:

```bash
aws cloudformation package --template-file infra/template.yaml --s3-bucket <your-bucket> --s3-prefix cfn --output-template-file packaged.yaml
```

Set `CreateGitHubOidcProvider` to `false` if IAM console > **Identity providers** already lists `token.actions.githubusercontent.com`, and `true` otherwise.

Read the database URL without echoing it or saving it in shell history. It is the same URL the laptop uses, ending in `?sslmode=require`. URL-encode any special characters in the password.

```bash
read -rs DBURL
```

Deploy, with your values in place of the `<...>` parts and of any names you changed:

```bash
aws cloudformation deploy --template-file packaged.yaml --stack-name investor-intelligence --capabilities CAPABILITY_IAM --parameter-overrides \
  ExistingBucketName=<your-bucket> \
  EcrRepositoryName=investor-intelligence \
  WorkerImageTag=<worker-tag> \
  VpcId=<vpc-id> \
  SaveSubnetIds=<subnet-a>,<subnet-b> \
  RdsSecurityGroupId=<sg-id> \
  RouteTableIds=<rtb-a>,<rtb-b> \
  "DatabaseUrl=$DBURL" \
  RdsInstanceId=investor-intelligence-db \
  GeminiApiKeyParamName=/investor-intel/gemini-api-key \
  GitHubRepository=<owner>/<repo> \
  CreateGitHubOidcProvider=<true-or-false>
```

`packaged.yaml` holds no secrets, but it is a build output, so delete it after the deploy. Print the stack outputs:

```bash
aws cloudformation describe-stacks --stack-name investor-intelligence --query "Stacks[0].Outputs" --output table
```

To ship a new worker image later, push it as in step 4 and run the same `deploy` with the new `WorkerImageTag`.

## 6. Give the laptop user only AppPolicy, and move its keys into a profile

1. IAM console > **Users** > the laptop user > **Permissions** > **Add permissions** > **Attach policies directly**. Search for `AppPolicy` (the name contains the stack name and `AppPolicy`; the `AppPolicyArn` output names it exactly), check it, then **Add permissions**.
2. On the same tab, remove every other policy the user has.
3. Store the laptop user's new access key (see the note before step 1) in a named profile, so it never sits in `.env`:

```bash
aws configure --profile investor-intelligence
```

Enter the key ID, the secret, region `us-east-1` and output `json`.

AppPolicy allows exactly this: `s3:PutObject` on `raw_reports/*` in the bucket, `states:StartExecution` on the state machine, DynamoDB `PutItem`, `GetItem` and `UpdateItem` on the task table, and `rds:StartDBInstance` and `rds:DescribeDBInstances` on the database.

For GitHub Actions, the `GitHubRoleArn` output is the role that CI on `main` can assume to push images. Wiring CI to it is a separate change.

## 7. Set `.env`

```
STEP_FUNCTIONS_STATE_MACHINE_ARN=<StateMachineArn output>
DYNAMODB_TASKS_TABLE=<TasksTableName output>
S3_BUCKET_NAME=<your-bucket>
DATABASE_URL=postgresql://<user>:<password>@<rds-endpoint>:5432/<db>?sslmode=require
AWS_REGION=us-east-1
AWS_PROFILE=investor-intelligence
```

Delete the `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY` lines. The app uses explicit keys when they are set and the profile otherwise.

## 8. Add a $5 budget

Billing and Cost Management console > **Budgets** > **Create budget** > **Use a template** > **Monthly cost budget**. Set the amount to `5.00`, add your email, and **Create budget**. The first two budgets in an account are free.

## 9. Optional: expire the work files after 7 days

Each upload leaves intermediate JSON under `work/<task_id>/`. To delete it automatically: S3 console > `<your-bucket>` > **Management** > **Create lifecycle rule**. Name it `expire-work`, choose **Limit the scope**, prefix `work/`, check **Expire current versions of objects**, enter `7` days, then **Create rule**.

## 10. Start and stop the database

The database stays stopped when nobody uses it. Start it before you work. It takes a few minutes:

```bash
aws rds start-db-instance --db-instance-identifier investor-intelligence-db --profile investor-intelligence
```

```bash
aws rds wait db-instance-available --db-instance-identifier investor-intelligence-db --profile investor-intelligence
```

The auto-stop Lambda checks every hour and stops the instance once `DatabaseConnections` has been 0 for the last 60 minutes. The app holds pooled connections while it runs, so the database stops about an hour after you close the app. It also catches AWS's automatic restart after 7 days stopped. To stop it at once: RDS console > `investor-intelligence-db` > **Actions** > **Stop temporarily**. AppPolicy cannot stop the database, so this needs your admin sign-in.

## 11. Smoke test

1. Start the database (step 10).
2. Start the app with the new `.env`: `uvicorn backend.app:app --port 8000`.
3. Open `http://localhost:8000` and upload a 10-K PDF.
4. Watch the status move through parsing, extracting_kpis, chunking_embedding and saving_database to completed. Embedding a long filing can take several minutes because of Gemini rate limits.
5. Step Functions console > the state machine whose name starts with `IngestionStateMachine` > **Executions** shows each run's graph. If a run fails, the task's message gives the reason, and each function's log group in CloudWatch holds its logs for 7 days.

## 12. Teardown

1. Detach AppPolicy from the laptop user (IAM > **Users** > the user > **Permissions** > **Remove**). CloudFormation cannot delete a policy that is still attached.
2. Delete the stack. This removes the table, functions, log groups, state machine, endpoint, schedule, roles and, if the stack created it, the OIDC provider:

```bash
aws cloudformation delete-stack --stack-name investor-intelligence
```

3. Optional: delete the `cfn/` and `work/` prefixes in the bucket and old `worker-*` images in ECR.

The bucket, the ECR repository and the RDS instance belong to you, not the stack, so they stay.

## Cost estimate

These numbers are estimates from us-east-1 list prices, not measurements. RDS is the only part that costs real money. At a few dozen uploads a month, Lambda, Step Functions (about 12 state transitions per upload), DynamoDB on-demand, the SSM standard parameter, EventBridge Scheduler and the S3 gateway endpoint stay inside their free allowances. S3 costs cents, and ECR about $0.10 per GB-month of images.

| RDS line | Price | Running 24/7 | Running 100 h/month |
|---|---|---|---|
| db.t4g.micro compute | $0.016/h | $11.68 | $1.60 |
| Public IPv4 address | $0.005/h while running | $3.65 | $0.50 |
| 20 GiB gp2 storage (paid even when stopped) | $0.115/GB-month | $2.30 | $2.30 |
| Backups up to 20 GiB | free | $0 | $0 |
| Total |  | about $17.60 | about $4.40 |

So the bill stays under $5 a month only while the database runs about 120 hours a month or less, roughly 4 hours a day. Billing > **Free tier** shows whether free-tier hours or credits cover RDS in your account's first months.
