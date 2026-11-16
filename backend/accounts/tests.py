import base64
import hashlib
import hmac
import json
import time
from unittest import mock

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from stations.models import Station, StationSettings

SECRET = "test-sso-secret-0123456789abcdef"
ENV = {"SMARTER_SSO_SECRET": SECRET, "AZURACAST_STATION": "demo_station", "AZURACAST_PUBLIC_URL": "http://localhost:8090"}


def b64(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def ticket(**claims):
    """What azuracast-plugin/src/SsoAction.php produces."""
    data = {"sub": 1, "email": "sam@example.test", "name": "Sam", "station": "demo_station",
            "exp": int(time.time()) + 60, "nonce": f"n{time.time_ns()}", **claims}
    body = b64(json.dumps(data).encode())
    sig = b64(hmac.new(SECRET.encode(), body.encode(), hashlib.sha256).digest())
    return f"{body}.{sig}"


@mock.patch.dict("os.environ", ENV)
class SignInTests(TestCase):
    def setUp(self):
        self.station = Station.objects.create(name="Demo Station", slug="ts")
        StationSettings.objects.create(station=self.station)
        self.client = APIClient()

    def sign_in(self, t):
        return self.client.post("/api/auth/azuracast/", {"ticket": t}, format="json")

    def test_config_points_at_the_plugin_route(self):
        self.assertEqual(self.client.get("/api/auth/config/").data["login_url"], "http://localhost:8090/smarteraudiodj/login")

    def test_ticket_gives_a_token_that_unlocks_the_api(self):
        self.assertEqual(self.client.get("/api/station/settings/").status_code, 401)
        response = self.sign_in(ticket())
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["user"], {"name": "Sam", "email": "sam@example.test", "via": "AzuraCast"})
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {response.data['token']}")
        self.assertEqual(self.client.get("/api/station/settings/").status_code, 200)
        self.assertEqual(self.client.get("/api/auth/me/").data["name"], "Sam")
        # Same AzuraCast user next time: same account, no duplicates.
        self.sign_in(ticket(name="Sam B"))
        self.assertEqual(get_user_model().objects.count(), 1)
        self.assertFalse(get_user_model().objects.get().has_usable_password())

    def test_rejects_expired_tampered_replayed_and_other_station_tickets(self):
        self.assertIn("expired", self.sign_in(ticket(exp=int(time.time()) - 1)).data["detail"])
        body, sig = ticket().split(".")
        forged = b64(json.dumps({"sub": 99, "station": "demo_station", "exp": int(time.time()) + 60, "nonce": "x"}).encode())
        self.assertEqual(self.sign_in(f"{forged}.{sig}").status_code, 401)
        self.assertEqual(self.sign_in("garbage").status_code, 401)
        good = ticket()
        self.assertEqual(self.sign_in(good).status_code, 200)
        self.assertIn("already used", self.sign_in(good).data["detail"])
        self.assertIn("different AzuraCast station", self.sign_in(ticket(station="other")).data["detail"])

    def test_disabled_account_cannot_sign_in(self):
        self.sign_in(ticket())
        get_user_model().objects.update(is_active=False)
        self.assertEqual(self.sign_in(ticket()).status_code, 401)

    def test_old_shared_operator_password_no_longer_works(self):
        get_user_model().objects.create_user("admin", password="local-test-password")
        self.client.credentials(HTTP_AUTHORIZATION="Basic " + base64.b64encode(b"admin:local-test-password").decode())
        self.assertEqual(self.client.get("/api/station/settings/").status_code, 401)

    def test_bad_or_expired_token_is_rejected(self):
        self.client.credentials(HTTP_AUTHORIZATION="Bearer not-a-token")
        self.assertEqual(self.client.get("/api/station/queue/").status_code, 401)

    def test_query_token_only_for_get(self):
        token = self.sign_in(ticket()).data["token"]
        self.assertEqual(self.client.get(f"/api/station/queue/?token={token}").status_code, 200)
        self.assertEqual(self.client.post(f"/api/station/queue/replenish/?token={token}").status_code, 401)

    def test_engine_token_is_required_and_never_empty(self):
        self.assertEqual(self.client.get("/api/playout/upcoming/", HTTP_X_PLAYOUT_TOKEN="wrong").status_code, 403)
        with override_settings(LIQUIDSOAP_CALLBACK_TOKEN=""):
            self.assertEqual(self.client.get("/api/playout/upcoming/", HTTP_X_PLAYOUT_TOKEN="").status_code, 403)
            self.assertEqual(self.client.get("/api/playout/upcoming/").status_code, 403)

    def test_engine_endpoints_still_use_their_own_token(self):
        response = self.client.get("/api/playout/upcoming/", HTTP_X_PLAYOUT_TOKEN=settings.LIQUIDSOAP_CALLBACK_TOKEN)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.client.get("/api/system/health/").status_code, 200)
