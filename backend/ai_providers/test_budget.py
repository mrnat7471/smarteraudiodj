from datetime import datetime, timezone as dt_timezone
from decimal import Decimal
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIClient

from presenters.links import settings_for as link_settings_for
from stations.models import Station, StationSettings

from . import budget
from .models import AIBudget, AIUsage

# 16 Nov 2026 12:00 UTC: Europe/London is on GMT, so 15.5 of 30 days have gone.
NOW = datetime(2026, 11, 16, 12, 0, tzinfo=dt_timezone.utc)


class BudgetTests(TestCase):
    def setUp(self):
        self.station = Station.objects.create(name="Demo Station", slug="ts", timezone="Europe/London")
        StationSettings.objects.create(station=self.station)

    def spend(self, usd, when=NOW):
        row = AIUsage.objects.create(station=self.station, purpose="dj_link", model="gpt-4.1-mini", cost_usd=Decimal(str(usd)))
        AIUsage.objects.filter(pk=row.pk).update(created_at=when)

    def set_budget(self, **kw):
        AIBudget.objects.update_or_create(station=self.station, defaults=kw)

    def test_period_is_the_calendar_month_in_station_time(self):
        start, end, elapsed, days = budget.period(self.station, NOW)
        self.assertEqual((start.day, start.month, end.month, days), (1, 11, 12, 30))
        self.assertAlmostEqual(elapsed, 15.5 / 30, places=4)

    def test_spent_counts_this_month_only(self):
        self.spend("1.25")
        self.spend("9.00", when=datetime(2026, 10, 20, tzinfo=dt_timezone.utc))
        self.assertEqual(budget.spent(self.station, NOW)["openai_usd"], 1.25)

    def test_no_budget_means_no_limit(self):
        self.spend("100")
        budget.check(self.station, "openai", 5, automatic=True, now=NOW)
        self.assertEqual(budget.pacing_state(self.station, "openai", NOW), "no budget")

    def test_used_budget_stops_everything_unless_payg(self):
        self.set_budget(openai_monthly_usd=Decimal("3.00"))
        self.spend("3.00")
        with self.assertRaisesRegex(budget.BudgetExceeded, "budget is used"):
            budget.check(self.station, "openai", 0, automatic=False, now=NOW)
        self.assertEqual(budget.pacing_state(self.station, "openai", NOW), "used")
        self.set_budget(openai_payg=True)
        budget.check(self.station, "openai", 0.01, automatic=False, now=NOW)
        budget.check(self.station, "openai", 0.01, automatic=True, now=NOW)  # PAYG: carry on past the budget
        self.assertEqual(budget.pacing_state(self.station, "openai", NOW), "payg")

    def test_automatic_work_is_paced_to_last_the_month(self):
        self.set_budget(openai_monthly_usd=Decimal("30.00"))  # $1/day; allowed now = 15.5 + 1
        self.spend("16.40")
        budget.check(self.station, "openai", 0.05, automatic=True, now=NOW)
        with self.assertRaisesRegex(budget.BudgetExceeded, "lasts the month"):
            budget.check(self.station, "openai", 0.20, automatic=True, now=NOW)
        budget.check(self.station, "openai", 0.20, automatic=False, now=NOW)  # manual still allowed
        self.spend("0.50")
        self.assertEqual(budget.pacing_state(self.station, "openai", NOW), "paced")

    def test_plan_estimates_links_from_settings(self):
        links = link_settings_for(self.station)
        links.enabled, links.every_n_songs, links.max_per_hour, links.target_length_seconds = True, 3, 6, 15
        links.save()
        with mock.patch("ai_providers.services.elevenlabs_model", return_value="eleven_flash_v2_5"):
            (link,) = budget.plan(self.station, NOW)
        # No songs: 3.5-minute default -> 60 / (3.5 * 3) = 5.7 links/hour, under the cap of 6.
        self.assertAlmostEqual(link.per_month, 60 / 10.5 * 24 * 30, places=3)
        self.assertEqual(round(link.credits_each), round(15 * 15 * 0.5))
        self.assertGreater(link.openai_each, 0)

    def test_suggestions_when_settings_exceed_budget(self):
        links = link_settings_for(self.station)
        links.enabled, links.every_n_songs, links.max_per_hour = True, 1, 12
        links.save()
        self.set_budget(elevenlabs_monthly_credits=10_000)
        with mock.patch("ai_providers.services.elevenlabs_model", return_value="eleven_flash_v2_5"):
            data = budget.summary(self.station, NOW)
        text = " ".join(data["suggestions"])
        self.assertIn("ElevenLabs: your settings need about", text)
        self.assertIn("AI DJ: link every", text)
        self.assertGreater(data["full_month"]["elevenlabs_credits"], 10_000)


class BudgetApiTests(TestCase):
    def setUp(self):
        self.station = Station.objects.create(name="Demo Station", slug="ts")
        StationSettings.objects.create(station=self.station)
        self.client = APIClient()
        self.client.force_authenticate(get_user_model().objects.create_user("op", password="pw"))

    def test_get_and_patch(self):
        data = self.client.get("/api/ai/budget/").data
        self.assertEqual((data["budget"]["openai_monthly_usd"], data["budget"]["openai_payg"]), (None, False))
        r = self.client.patch("/api/ai/budget/", {"openai_monthly_usd": "5", "elevenlabs_monthly_credits": 30000,
                                                  "elevenlabs_payg": True}, format="json")
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual((r.data["budget"]["openai_monthly_usd"], r.data["budget"]["elevenlabs_monthly_credits"],
                          r.data["budget"]["elevenlabs_payg"], r.data["budget"]["openai_payg"]), (5.0, 30000, True, False))
        self.assertEqual(self.client.patch("/api/ai/budget/", {"openai_monthly_usd": "lots"}, format="json").status_code, 400)
        r = self.client.patch("/api/ai/budget/", {"openai_monthly_usd": ""}, format="json")
        self.assertIsNone(r.data["budget"]["openai_monthly_usd"])
