"""Presigned S3 upload URLs for manual-report attachments (ADR 0006 §API).

The client PUTs the file bytes straight to S3 with the returned URL; the API
never proxies the payload. boto3 is imported lazily so importing this module
in the no-S3 test path costs nothing.
"""

_EXPIRES_SECONDS = 900


def presigned_put_url(*, bucket: str, key: str, region: str, content_type: str) -> str:
    import boto3

    client = boto3.client("s3", region_name=region)
    url: str = client.generate_presigned_url(
        "put_object",
        Params={"Bucket": bucket, "Key": key, "ContentType": content_type},
        ExpiresIn=_EXPIRES_SECONDS,
    )
    return url
