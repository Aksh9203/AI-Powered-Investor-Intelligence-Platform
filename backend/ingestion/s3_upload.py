import logging
import os
import uuid
from typing import Dict, Any, Optional
import boto3

from backend.config.settings import get_settings

logger = logging.getLogger("backend.ingestion.s3")
settings = get_settings()


class S3Uploader:
    """
    Stores raw 10-K/10-Q report PDFs: in Amazon S3 in AWS mode, on local disk otherwise.
    """

    def __init__(self):
        self.bucket_name = settings.S3_BUCKET_NAME
        self.region = settings.AWS_REGION
        self._s3_client = None

    @property
    def client(self):
        if self._s3_client is None:
            kwargs = {"region_name": self.region}
            if settings.AWS_ACCESS_KEY_ID and settings.AWS_SECRET_ACCESS_KEY:
                kwargs["aws_access_key_id"] = settings.AWS_ACCESS_KEY_ID
                kwargs["aws_secret_access_key"] = settings.AWS_SECRET_ACCESS_KEY
                if settings.AWS_SESSION_TOKEN:
                    kwargs["aws_session_token"] = settings.AWS_SESSION_TOKEN

            self._s3_client = boto3.client("s3", **kwargs)
        return self._s3_client

    def upload_file_bytes(
        self,
        file_bytes: bytes,
        filename: str,
        content_type: str = "application/pdf",
        metadata: Optional[Dict[str, str]] = None
    ) -> Dict[str, Any]:
        """
        Uploads document bytes to S3. Raises botocore errors; there is no local fallback.
        """
        doc_id = str(uuid.uuid4())
        safe_filename = os.path.basename(filename)
        s3_key = f"raw_reports/{doc_id}/{safe_filename}"

        meta = metadata or {}
        meta["original_filename"] = safe_filename

        logger.info(f"Uploading {safe_filename} to s3://{self.bucket_name}/{s3_key}...")
        self.client.put_object(
            Bucket=self.bucket_name,
            Key=s3_key,
            Body=file_bytes,
            ContentType=content_type,
            Metadata=meta
        )
        s3_uri = f"s3://{self.bucket_name}/{s3_key}"
        logger.info(f"S3 upload successful: {s3_uri}")
        return {
            "s3_bucket": self.bucket_name,
            "s3_key": s3_key,
            "s3_uri": s3_uri,
            "document_id": doc_id,
            "storage_type": "s3"
        }

    def save_local(self, file_bytes: bytes, filename: str) -> Dict[str, Any]:
        """
        Stores document bytes under LOCAL_DATA_DIR/raw_pdfs (local mode). Never calls AWS.
        """
        doc_id = str(uuid.uuid4())
        local_dir = os.path.join(settings.LOCAL_DATA_DIR, "raw_pdfs")
        os.makedirs(local_dir, exist_ok=True)
        local_path = os.path.join(local_dir, f"{doc_id}_{os.path.basename(filename)}")
        with open(local_path, "wb") as f:
            f.write(file_bytes)

        return {
            "s3_uri": f"file://{local_path}",
            "document_id": doc_id,
            "storage_type": "local"
        }


s3_uploader = S3Uploader()
