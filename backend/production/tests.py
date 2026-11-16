from django.test import SimpleTestCase
from .services import presenter_fits_intro, traffic_timeline

class ProductionTimingTests(SimpleTestCase):
    def test_reporter_never_starts_before_three_second_stinger(self):
        timeline=traffic_timeline(4.2,18.5,solo_seconds=2)
        self.assertEqual(timeline.reporter_start,7.2)
    def test_return_waits_for_report_and_bed_fade(self):
        timeline=traffic_timeline(4,20,3,1.5)
        self.assertEqual(timeline.reporter_end,27)
        self.assertEqual(timeline.return_start,28.5)
    def test_presenter_protects_first_vocal(self):
        self.assertTrue(presenter_fits_intro(6.5,7))
        self.assertFalse(presenter_fits_intro(7,7))

