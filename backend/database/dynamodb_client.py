"""Shared DynamoDB client factory for AWS-mode stores (tasks, metrics, chunks)."""
import boto3

from backend.config.settings import get_settings


def create_dynamodb_client():
    """Creates a boto3 DynamoDB client using explicit Settings credentials when set, else the default chain."""
    settings = get_settings()
    kwargs = {"region_name": settings.AWS_REGION}
    if settings.AWS_ACCESS_KEY_ID and settings.AWS_SECRET_ACCESS_KEY:
        kwargs["aws_access_key_id"] = settings.AWS_ACCESS_KEY_ID
        kwargs["aws_secret_access_key"] = settings.AWS_SECRET_ACCESS_KEY
        if settings.AWS_SESSION_TOKEN:
            kwargs["aws_session_token"] = settings.AWS_SESSION_TOKEN
    return boto3.client("dynamodb", **kwargs)
