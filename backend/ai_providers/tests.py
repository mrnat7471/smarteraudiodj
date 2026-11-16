from django.test import SimpleTestCase
from .services import decrypt_secret, encrypt_secret
class CredentialTests(SimpleTestCase):
    def test_encrypted_secret_round_trip(self):
        encrypted=encrypt_secret("secret-value")
        self.assertNotIn(b"secret-value",encrypted)
        self.assertEqual(decrypt_secret(encrypted),"secret-value")



from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from ai_providers.models import AIProviderConfiguration, AIUsage
from ai_providers import services as ai
from stations.models import Station, StationSettings


class OpenAIUsageTests(TestCase):
    def setUp(self):
        self.station = Station.objects.create(name="S", slug="s")
        StationSettings.objects.create(station=self.station)
        self.provider = AIProviderConfiguration.objects.create(station=self.station, kind="openai", enabled=True,
                                                               model="gpt-4.1-mini", encrypted_api_key=ai.encrypt_secret("sk-x"))

    def test_cost_from_exact_tokens(self):
        row = ai.record_openai_usage(self.station, "traffic_script", "gpt-4.1-mini", SimpleNamespace(input_tokens=1_500, output_tokens=200))
        # 1500 * 0.40/1M + 200 * 1.60/1M
        self.assertEqual(row.cost_usd, Decimal("0.000920"))

    def test_unknown_model_has_no_price_until_set(self):
        self.assertIsNone(ai.record_openai_usage(self.station, "x", "some-new-model", SimpleNamespace(input_tokens=10, output_tokens=10)).cost_usd)
        self.provider.settings = {"input_per_million": "2", "output_per_million": "8"}
        self.provider.save()
        row = ai.record_openai_usage(self.station, "x", "some-new-model", SimpleNamespace(input_tokens=1_000_000, output_tokens=0))
        self.assertEqual(row.cost_usd, Decimal("2.000000"))

    def test_generate_records_usage(self):
        client = mock.MagicMock()
        client.responses.create.return_value = SimpleNamespace(output_text="Hi", usage=SimpleNamespace(input_tokens=100, output_tokens=50))
        with mock.patch.object(ai, "_openai_client", return_value=(client, "gpt-4.1-mini")):
            ai.openai_generate("i", "x", self.station, purpose="shoutout_script")
        row = AIUsage.objects.get()
        self.assertEqual((row.purpose, row.input_tokens, row.output_tokens), ("shoutout_script", 100, 50))

    def test_balance_counts_down_from_when_it_was_entered(self):
        old = ai.record_openai_usage(self.station, "x", "gpt-4.1-mini", SimpleNamespace(input_tokens=1_000_000, output_tokens=0))
        AIUsage.objects.filter(pk=old.pk).update(created_at=timezone.now() - timedelta(days=1))
        api = APIClient()
        api.force_authenticate(get_user_model().objects.create_user("op", password="pw"))
        self.assertEqual(api.patch(f"/api/ai/providers/{self.provider.id}/", {"settings": {"balance_usd": "10.00"}}, format="json").status_code, 200)
        self.provider.refresh_from_db()
        self.assertIsNotNone(self.provider.settings["balance_set_at"])
        ai.record_openai_usage(self.station, "x", "gpt-4.1-mini", SimpleNamespace(input_tokens=0, output_tokens=1_000_000))
        data = api.get("/api/ai/openai/usage/").data
        self.assertEqual(data["remaining_usd"], 8.40)          # 10.00 - 1.60 (the earlier 0.40 is excluded)
        self.assertEqual(data["month"]["calls"], 2)
        self.assertEqual(data["price_per_million"], {"input": 0.4, "output": 1.6})
        self.assertEqual(data["scripts_left"], 8)              # 8.40 / average 1.00 per call
