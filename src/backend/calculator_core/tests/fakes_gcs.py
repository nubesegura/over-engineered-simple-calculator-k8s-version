"""Stands in for a Cloud Storage bucket: the calls of the object store."""

from typing import Any

from google.api_core import exceptions


class FakeBlob:
    def __init__(self, bucket: FakeBucket, name: str) -> None:
        self.bucket = bucket
        self.name = name

    def download_as_bytes(self, start: int, end: int, raw_download: bool, **kwargs: Any) -> bytes:
        assert raw_download, "a transcoded download would ignore the range"
        self.bucket.check("download")
        if self.name not in self.bucket.objects:
            raise exceptions.NotFound("no object")  # type: ignore[no-untyped-call]
        body = self.bucket.objects[self.name]
        if not body:
            raise exceptions.RequestRangeNotSatisfiable("empty")  # type: ignore[no-untyped-call]
        return body[start : end + 1]

    def upload_from_string(self, data: bytes, **kwargs: Any) -> None:
        self.bucket.check("upload")
        self.bucket.objects[self.name] = data

    def delete(self, **kwargs: Any) -> None:
        self.bucket.check("delete")
        del self.bucket.objects[self.name]


class FakeBucket:
    def __init__(self, objects: dict[str, bytes]) -> None:
        self.objects = dict(objects)
        self.failures: dict[str, Exception] = {}

    def check(self, action: str) -> None:
        if action in self.failures:
            raise self.failures[action]

    def blob(self, name: str) -> FakeBlob:
        return FakeBlob(self, name)

    def copy_blob(self, blob: FakeBlob, destination: FakeBucket, name: str, **kw: Any) -> None:
        self.check("copy")
        destination.objects[name] = self.objects[blob.name]
