"""Sign in with AzuraCast.

The AzuraCast plugin (azuracast-plugin/src/SsoAction.php) signs a 60-second,
single-use ticket for a user allowed to manage the station's broadcasting.
The backend verifies it with the shared SMARTER_SSO_SECRET and issues its own
API token (signed, 12 hours), sent as "Authorization: Bearer <token>".
"""

import base64
import hashlib
import hmac
import json
import os
import time
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.core import signing
from django.db import IntegrityError, transaction
from django.utils import timezone
from rest_framework import authentication, exceptions

from .models import AzuraCastIdentity, UsedSsoTicket

TOKEN_SALT = "smarteraudiodj.api-token"
TOKEN_MAX_AGE = 12 * 3600


class SsoError(Exception):
    pass


def _b64decode(value):
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def _secret():
    secret = os.getenv("SMARTER_SSO_SECRET", "")
    if len(secret) < 16:
        raise SsoError("Sign-in with AzuraCast is not configured (SMARTER_SSO_SECRET).")
    return secret.encode()


def login_url():
    base = os.getenv("AZURACAST_PUBLIC_URL", "").rstrip("/")
    return f"{base}/smarteraudiodj/login" if base else ""


@transaction.atomic
def redeem_ticket(ticket):
    """Verify a plugin ticket and return the signed-in Django user."""
    try:
        body, signature = ticket.split(".", 1)
        expected = hmac.new(_secret(), body.encode(), hashlib.sha256).digest()
        if not hmac.compare_digest(expected, _b64decode(signature)):
            raise SsoError("The sign-in ticket is not valid.")
        claims = json.loads(_b64decode(body))
    except SsoError:
        raise
    except Exception as exc:
        raise SsoError("The sign-in ticket is malformed.") from exc
    if int(claims.get("exp", 0)) < time.time():
        raise SsoError("The sign-in ticket has expired. Please sign in again.")
    station = os.getenv("AZURACAST_STATION", "")
    if station and claims.get("station") != station:
        raise SsoError("The ticket is for a different AzuraCast station.")
    UsedSsoTicket.objects.filter(used_at__lt=timezone.now() - timedelta(hours=1)).delete()
    try:
        with transaction.atomic():
            UsedSsoTicket.objects.create(nonce=str(claims["nonce"])[:64])
    except IntegrityError as exc:
        raise SsoError("This sign-in ticket was already used. Please sign in again.") from exc

    User = get_user_model()
    identity = AzuraCastIdentity.objects.select_related("user").filter(azuracast_user_id=int(claims["sub"])).first()
    if identity is None:
        user = User.objects.create(username=f"azuracast-{int(claims['sub'])}", email=claims.get("email", ""))
        user.set_unusable_password()  # only AzuraCast can sign this user in
        user.save()
        identity = AzuraCastIdentity(user=user, azuracast_user_id=int(claims["sub"]))
    user = identity.user
    if not user.is_active:
        raise SsoError("This account is disabled in SMARTERaudiodj.")
    identity.email = claims.get("email", "")
    identity.name = (claims.get("name") or "")[:150]
    identity.save()
    user.email, user.first_name = identity.email, identity.name[:150]
    user.last_login = timezone.now()
    user.save(update_fields=["email", "first_name", "last_login"])
    return user


def issue_token(user):
    return signing.dumps({"uid": user.pk}, salt=TOKEN_SALT, compress=True)


def user_for_token(token):
    try:
        data = signing.loads(token, salt=TOKEN_SALT, max_age=TOKEN_MAX_AGE)
    except signing.SignatureExpired as exc:
        raise exceptions.AuthenticationFailed("Your session expired. Please sign in with AzuraCast again.") from exc
    except signing.BadSignature as exc:
        raise exceptions.AuthenticationFailed("Invalid session token.") from exc
    user = get_user_model().objects.filter(pk=data.get("uid"), is_active=True).first()
    if user is None:
        raise exceptions.AuthenticationFailed("This account no longer exists.")
    return user


class BearerTokenAuthentication(authentication.BaseAuthentication):
    """Authorization: Bearer <token>; ?token=<token> is accepted on GET
    (audio elements cannot send headers)."""

    def authenticate(self, request):
        header = request.headers.get("Authorization", "")
        token = header[7:].strip() if header.startswith("Bearer ") else ""
        if not token and request.method == "GET":
            token = request.query_params.get("token", "")
        if not token:
            return None
        return user_for_token(token), token

    def authenticate_header(self, request):
        return 'Bearer realm="SMARTERaudiodj"'
