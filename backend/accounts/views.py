from rest_framework.decorators import api_view, permission_classes, throttle_classes
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.throttling import AnonRateThrottle

from .sso import SsoError, issue_token, login_url, redeem_ticket


class SignInThrottle(AnonRateThrottle):
    rate = "30/min"


@api_view(["GET"])
@permission_classes([AllowAny])
def auth_config(request):
    """Public: where to send people to sign in."""
    return Response({"login_url": login_url(), "provider": "AzuraCast"})


@api_view(["POST"])
@permission_classes([AllowAny])
@throttle_classes([SignInThrottle])
def azuracast_sign_in(request):
    """Exchange a ticket from the AzuraCast plugin for an API token."""
    try:
        user = redeem_ticket(str(request.data.get("ticket", "")))
    except SsoError as exc:
        return Response({"detail": str(exc)}, status=401)
    return Response({"token": issue_token(user), "user": _me(user)})


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def me(request):
    return Response(_me(request.user))


def _me(user):
    identity = getattr(user, "azuracast", None)
    return {"name": (identity.name if identity else "") or user.get_username(),
            "email": identity.email if identity else user.email,
            "via": "AzuraCast" if identity else "local"}
