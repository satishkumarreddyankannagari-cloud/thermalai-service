from io import BytesIO

from minio import Minio

from app.core.config import settings


class MinIOService:

    def __init__(self):
        self.client = Minio(
            settings.MINIO_ENDPOINT,
            access_key=settings.MINIO_ACCESS_KEY,
            secret_key=settings.MINIO_SECRET_KEY,
            secure=settings.MINIO_SECURE,
        )

        self.bucket_name = settings.MINIO_BUCKET_NAME

    def ensure_bucket(self) -> None:
        if not self.client.bucket_exists(self.bucket_name):
            self.client.make_bucket(self.bucket_name)

    def upload_file(
        self,
        file_name: str,
        file_data: bytes,
        content_type: str,
    ) -> str:

        self.ensure_bucket()

        self.client.put_object(
            bucket_name=self.bucket_name,
            object_name=file_name,
            data=BytesIO(file_data),
            length=len(file_data),
            content_type=content_type,
        )

        return file_name

        
    def download_file(self, object_name: str) -> bytes:
        response = None

        try:
            response = self.client.get_object(
                bucket_name=self.bucket_name,
                object_name=object_name,
            )
            return response.read()
        finally:
            if response is not None:
                response.close()
                response.release_conn()

    def delete_file(self, object_name: str) -> None:
        """Delete an object from the configured MinIO bucket."""
        self.client.remove_object(
            bucket_name=self.bucket_name,
            object_name=object_name,
        )
