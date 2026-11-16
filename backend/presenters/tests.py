from django.test import SimpleTestCase
from .services import sanitise_emotion_tags

class EmotionTagTests(SimpleTestCase):
    def test_removes_trailing_tag(self): self.assertEqual(sanitise_emotion_tags("Great song! [excited]"), "Great song!")
    def test_keeps_leading_and_inline_tags(self): self.assertEqual(sanitise_emotion_tags("[softly] Hello [pause] there."), "[softly] Hello [pause] there.")
    def test_removes_multiple_trailing_tags(self): self.assertEqual(sanitise_emotion_tags("Done [pause] [chuckling]"), "Done")

