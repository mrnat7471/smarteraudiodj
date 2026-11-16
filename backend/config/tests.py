import tempfile
from pathlib import Path

from django.test import SimpleTestCase, override_settings


class MediaFileTests(SimpleTestCase):
    def setUp(self):
        self.temporary_media = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary_media.cleanup)
        self.media_root = Path(self.temporary_media.name)
        (self.media_root / "sample.mp3").write_bytes(b"0123456789")

    def test_serves_requested_byte_range(self):
        with override_settings(MEDIA_ROOT=self.media_root):
            response = self.client.get("/media/sample.mp3", HTTP_RANGE="bytes=2-5")

        self.assertEqual(response.status_code, 206)
        self.assertEqual(response["Content-Range"], "bytes 2-5/10")
        self.assertEqual(response["Content-Length"], "4")
        self.assertEqual(response["Accept-Ranges"], "bytes")
        self.assertEqual(b"".join(response.streaming_content), b"2345")

    def test_serves_suffix_range(self):
        with override_settings(MEDIA_ROOT=self.media_root):
            response = self.client.get("/media/sample.mp3", HTTP_RANGE="bytes=-3")

        self.assertEqual(response.status_code, 206)
        self.assertEqual(response["Content-Range"], "bytes 7-9/10")
        self.assertEqual(b"".join(response.streaming_content), b"789")

    def test_rejects_unsatisfiable_range(self):
        with override_settings(MEDIA_ROOT=self.media_root):
            response = self.client.get("/media/sample.mp3", HTTP_RANGE="bytes=20-30")

        self.assertEqual(response.status_code, 416)
        self.assertEqual(response["Content-Range"], "bytes */10")

    def test_full_response_advertises_range_support(self):
        with override_settings(MEDIA_ROOT=self.media_root):
            response = self.client.get("/media/sample.mp3")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Length"], "10")
        self.assertEqual(response["Accept-Ranges"], "bytes")
        self.assertEqual(b"".join(response.streaming_content), b"0123456789")
