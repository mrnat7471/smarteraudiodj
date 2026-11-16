from io import BytesIO
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase
from .services import validate_audio
class UploadValidationTests(SimpleTestCase):
    def test_rejects_extension_only(self):
        with self.assertRaises(ValidationError): validate_audio(SimpleUploadedFile("fake.mp3",b"not audio",content_type="audio/mpeg"))
    def test_accepts_mp3_signature_for_probe_stage(self):
        validate_audio(SimpleUploadedFile("audio.bin",b"ID3"+b"\0"*20,content_type="application/octet-stream"))

