import json
import logging
import uuid
from typing import Dict, Any, Optional
import boto3
from botocore.exceptions import BotoCoreError, ClientError

from backend.config.settings import get_settings

logger = logging.getLogger("backend.ingestion.stepfunctions")
settings = get_settings()


class StepFunctionsTrigger:
    """
    Triggers AWS Step Functions state machine execution to orchestrate
    the asynchronous document ingestion pipeline.
    """

    def __init__(self):
        self.state_machine_arn = settings.STEP_FUNCTIONS_STATE_MACHINE_ARN
        self.region = settings.AWS_REGION
        self._client = None

    @property
    def client(self):
        if self._client is None:
            kwargs = {"region_name": self.region}
            if settings.AWS_ACCESS_KEY_ID and settings.AWS_SECRET_ACCESS_KEY:
                kwargs["aws_access_key_id"] = settings.AWS_ACCESS_KEY_ID
                kwargs["aws_secret_access_key"] = settings.AWS_SECRET_ACCESS_KEY
                if settings.AWS_SESSION_TOKEN:
                    kwargs["aws_session_token"] = settings.AWS_SESSION_TOKEN

            self._client = boto3.client("stepfunctions", **kwargs)
        return self._client

    def trigger_pipeline(
        self,
        task_id: str,
        s3_bucket: str,
        s3_key: str,
        filename: str,
        metadata: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        """
        Starts execution of the Step Functions state machine.
        """
        payload = {
            "task_id": task_id,
            "s3_bucket": s3_bucket,
            "s3_key": s3_key,
            "filename": filename,
            "metadata": metadata or {}
        }

        execution_name = f"ingest-{task_id[:8]}-{uuid.uuid4().hex[:6]}"

        if self.state_machine_arn:
            try:
                logger.info(f"Triggering Step Functions state machine: {self.state_machine_arn}...")
                response = self.client.start_execution(
                    stateMachineArn=self.state_machine_arn,
                    name=execution_name,
                    input=json.dumps(payload)
                )
                logger.info(f"Step Functions execution started: {response['executionArn']}")
                return {
                    "task_id": task_id,
                    "execution_arn": response["executionArn"],
                    "status": "RUNNING",
                    "mode": "aws_step_functions"
                }
            except (BotoCoreError, ClientError) as exc:
                logger.warning(f"Could not trigger Step Functions ({exc}). Using local worker mode.")

        return {
            "task_id": task_id,
            "execution_arn": f"local-exec-{execution_name}",
            "status": "RUNNING",
            "mode": "local_background"
        }


step_functions_trigger = StepFunctionsTrigger()
