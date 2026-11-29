"""Verify R2 access using a temporary, non-clinical object."""

from __future__ import annotations

from uuid import uuid4

from botocore.exceptions import BotoCoreError, ClientError

from app.services.r2_storage import R2Storage, is_r2_configured
from app.services.storage import StorageUnavailable


TEST_PREFIX = "connectivity-tests"
PROBE_BODY = b"R2 connectivity probe; no patient data.\n"


def _client_error_code(error: ClientError) -> str:
    return str(error.response.get("Error", {}).get("Code", "ClientError"))


def run_connectivity_check() -> int:
    if not is_r2_configured():
        print("Configuration: FAIL (required R2 settings are incomplete or inconsistent)")
        return 2

    try:
        storage = R2Storage()
    except StorageUnavailable:
        print("Client initialization: FAIL (R2 configuration is unavailable)")
        return 2

    object_key = f"{TEST_PREFIX}/{uuid4().hex}/probe.txt"
    upload_attempted = False
    result = 0
    operation = "bucket authentication/access"

    try:
        storage.client.head_bucket(Bucket=storage.bucket)
        print("Bucket authentication/access: PASS")

        operation = "test object upload"
        upload_attempted = True
        storage.client.put_object(
            Bucket=storage.bucket,
            Key=object_key,
            Body=PROBE_BODY,
            ContentType="text/plain",
        )
        print("Test object upload: PASS")

        operation = "test object retrieval"
        response = storage.client.get_object(Bucket=storage.bucket, Key=object_key)
        try:
            retrieved = response["Body"].read(len(PROBE_BODY) + 1)
        finally:
            response["Body"].close()
        if retrieved != PROBE_BODY:
            raise ValueError("Retrieved probe content did not match")
        print("Test object retrieval: PASS")
    except ClientError as exc:
        print(f"{operation}: FAIL ({_client_error_code(exc)})")
        result = 1
    except (BotoCoreError, StorageUnavailable):
        print(f"{operation}: FAIL (storage client error)")
        result = 1
    except ValueError:
        print(f"{operation}: FAIL (probe content mismatch)")
        result = 1
    finally:
        if upload_attempted:
            try:
                storage.client.delete_object(Bucket=storage.bucket, Key=object_key)
                try:
                    storage.client.head_object(Bucket=storage.bucket, Key=object_key)
                except ClientError as exc:
                    if _client_error_code(exc) not in ("404", "NoSuchKey", "NotFound"):
                        raise
                    print("Test object deletion: PASS")
                else:
                    print("Test object deletion: FAIL (object still exists)")
                    result = 1
            except ClientError as exc:
                print(f"Test object deletion: FAIL ({_client_error_code(exc)})")
                result = 1
            except BotoCoreError:
                print("Test object deletion: FAIL (storage client error)")
                result = 1

    return result


if __name__ == "__main__":
    raise SystemExit(run_connectivity_check())
