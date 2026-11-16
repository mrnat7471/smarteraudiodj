from django.db import models
from core.models import UUIDModel

class AIProviderConfiguration(UUIDModel):
    station = models.ForeignKey("stations.Station", on_delete=models.CASCADE, related_name="ai_providers")
    kind = models.CharField(max_length=30)
    enabled = models.BooleanField(default=False)
    model = models.CharField(max_length=100, blank=True)
    encrypted_api_key = models.BinaryField(blank=True, default=bytes)
    settings = models.JSONField(default=dict, blank=True)
    last_error = models.TextField(blank=True)
    class Meta:
        constraints = [models.UniqueConstraint(fields=("station", "kind"), name="unique_station_ai_provider")]
    @property
    def configured(self): return bool(self.encrypted_api_key)



class AIUsage(UUIDModel):
    """One paid AI call and what it cost (tokens reported by the provider)."""
    station = models.ForeignKey("stations.Station", on_delete=models.CASCADE, related_name="ai_usage")
    provider = models.CharField(max_length=30, default="openai")
    purpose = models.CharField(max_length=40, blank=True)
    model = models.CharField(max_length=100, blank=True)
    input_tokens = models.PositiveIntegerField(default=0)
    output_tokens = models.PositiveIntegerField(default=0)
    # None when no price is known for the model.
    cost_usd = models.DecimalField(max_digits=12, decimal_places=6, null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]


class AIBudget(UUIDModel):
    """Monthly AI budgets (calendar month, station timezone). Blank = no limit."""
    station = models.OneToOneField("stations.Station", on_delete=models.CASCADE, related_name="ai_budget")
    openai_monthly_usd = models.DecimalField(max_digits=9, decimal_places=2, null=True, blank=True)
    elevenlabs_monthly_credits = models.PositiveIntegerField(null=True, blank=True)
    # Pay as you go: keep going once the month's budget is used (off by default).
    openai_payg = models.BooleanField(default=False)
    elevenlabs_payg = models.BooleanField(default=False)
