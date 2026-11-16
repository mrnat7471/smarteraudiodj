from django.conf import settings
from django.db import models


class AzuraCastIdentity(models.Model):
    """Links a Django user to the AzuraCast account that signs them in."""
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="azuracast")
    azuracast_user_id = models.PositiveIntegerField(unique=True)
    email = models.EmailField()
    name = models.CharField(max_length=150, blank=True)
    last_login_at = models.DateTimeField(auto_now=True)


class UsedSsoTicket(models.Model):
    """Single-use sign-in tickets: a replayed ticket is refused."""
    nonce = models.CharField(max_length=64, unique=True)
    used_at = models.DateTimeField(auto_now_add=True, db_index=True)
