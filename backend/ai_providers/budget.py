"""Monthly AI budgets: what has been spent, what the settings will cost, and
pacing so the budget lasts the whole month.

* OpenAI is counted in USD from exact token usage (AIUsage); moderation is
  free and not counted.
* ElevenLabs is counted in credits (characters x model rate) per voiced clip.
* The month is the calendar month in the station's timezone.
* Automatic work (AI DJ links, scheduled traffic) is *paced*: it only runs
  while month-to-date spend is within the budget's share of the month so far
  (plus one day's allowance). Anything (manual too) stops once the budget is
  used, unless pay-as-you-go is on for that provider.
"""

import calendar
import math
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from django.db.models import Avg, Sum
from django.utils import timezone

CHARS_PER_SECOND = 15            # broadcast speech
WORDS_PER_SECOND = 2.5
TOKENS_PER_WORD = 1.4
# Prompt sizes before there is history (instructions + data), in tokens.
DEFAULT_INPUT_TOKENS = {"dj_link": 550, "traffic_script": 3500, "shoutout_script": 450}
FEATURES = {"dj_link": "AI DJ links", "traffic_script": "Traffic reports", "shoutout_script": "Shoutouts"}
VOICE_KIND = {"dj_link": "dj_link", "traffic_script": "traffic", "shoutout_script": "shoutout"}


class BudgetExceeded(RuntimeError):
    pass


def budget_for(station):
    from .models import AIBudget
    budget, _ = AIBudget.objects.get_or_create(station=station)
    return budget


def period(station, now=None):
    """(start, end, elapsed fraction, days in month) for the current month."""
    now = now or timezone.now()
    tz = ZoneInfo(station.timezone or "UTC")
    local = now.astimezone(tz)
    start = local.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    days = calendar.monthrange(local.year, local.month)[1]
    end = start + timedelta(days=days)
    elapsed = (now - start).total_seconds() / (end - start).total_seconds()
    return start, end, min(1.0, max(0.0, elapsed)), days


def _credits_of(asset, station):
    from .services import elevenlabs_model, estimate_credits
    if asset.credits_used is not None:
        return asset.credits_used
    return estimate_credits("x" * (asset.characters or 0), asset.model or elevenlabs_model(station)) if asset.characters else 0


def spent(station, now=None):
    """Month-to-date: OpenAI USD and ElevenLabs credits."""
    from presenters.models import GeneratedVoiceAsset
    from .models import AIUsage
    start, end, *_ = period(station, now)
    usd = AIUsage.objects.filter(station=station, provider="openai", created_at__gte=start, created_at__lt=end) \
        .aggregate(v=Sum("cost_usd"))["v"] or Decimal("0")
    voices = GeneratedVoiceAsset.objects.filter(script__station=station, provider="elevenlabs", created_at__gte=start, created_at__lt=end)
    return {"openai_usd": float(usd), "elevenlabs_credits": sum(_credits_of(v, station) for v in voices)}


def _avg_openai_cost(station, purpose, words):
    from .models import AIUsage
    from .services import openai_prices
    avg = AIUsage.objects.filter(station=station, purpose=purpose, cost_usd__isnull=False).aggregate(v=Avg("cost_usd"))["v"]
    if avg is not None:
        return float(avg), "history"
    from .services import _station_provider
    provider = _station_provider(station, "openai")
    model = provider.model if provider and provider.model else "gpt-4.1-mini"
    price = openai_prices(station, model) or (0.40, 1.60)
    tokens_in, tokens_out = DEFAULT_INPUT_TOKENS[purpose], words * TOKENS_PER_WORD
    return (tokens_in * price[0] + tokens_out * price[1]) / 1_000_000, "estimate"


def _avg_credits(station, kind, seconds):
    from presenters.models import GeneratedVoiceAsset
    from .services import elevenlabs_model, estimate_credits
    voices = list(GeneratedVoiceAsset.objects.filter(script__station=station, provider="elevenlabs",
                                                     script__prompt_context__kind=kind).order_by("-created_at")[:20])
    values = [_credits_of(v, station) for v in voices if v.characters or v.credits_used]
    if values:
        return sum(values) / len(values), "history"
    return estimate_credits("x" * int(seconds * CHARS_PER_SECOND), elevenlabs_model(station)), "estimate"


def _average_song_minutes(station):
    from music.models import TrackCuePoints
    rows = TrackCuePoints.objects.filter(track__station=station, track__enabled=True).values_list("cue_in", "cue_out")
    lengths = [float(b - a) for a, b in rows if b > a]
    return (sum(lengths) / len(lengths) / 60) if lengths else 3.5


@dataclass
class FeaturePlan:
    key: str
    label: str
    per_month: float
    openai_each: float
    credits_each: float
    basis: str

    def as_dict(self):
        return {"key": self.key, "label": self.label, "per_month": round(self.per_month),
                "openai_usd_each": round(self.openai_each, 5), "credits_each": round(self.credits_each),
                "openai_usd_month": round(self.per_month * self.openai_each, 2),
                "credits_month": round(self.per_month * self.credits_each), "basis": self.basis}


def plan(station, now=None, link_settings=None, traffic_settings=None):
    """What the current settings cost in a full month."""
    from presenters.links import settings_for as link_settings_for
    from traffic.schedule import slots_between
    from traffic.services import settings_for as traffic_settings_for
    from shoutouts.models import Shoutout
    from shoutouts.services import settings_for as shoutout_settings_for
    start, end, _, days = period(station, now)
    features = []

    links = link_settings or link_settings_for(station)
    if links.enabled:
        song = _average_song_minutes(station)
        per_hour = min(links.max_per_hour, 60 / (song * links.every_n_songs))
        words = round(links.target_length_seconds * WORDS_PER_SECOND)
        usd, b1 = _avg_openai_cost(station, "dj_link", words)
        credits, b2 = _avg_credits(station, "dj_link", links.target_length_seconds)
        features.append(FeaturePlan("dj_link", FEATURES["dj_link"], per_hour * 24 * days, usd, credits,
                                    f"{per_hour:.1f}/hour with {song:.1f}-minute songs; cost per link from {b1 if b1 == b2 else 'estimates and history'}"))

    traffic = traffic_settings or traffic_settings_for(station)
    if traffic.schedule_enabled:
        count = len(slots_between(traffic, ZoneInfo(station.timezone or "UTC"), start, end))
        words = round(traffic.target_length_seconds * WORDS_PER_SECOND)
        usd, b1 = _avg_openai_cost(station, "traffic_script", words)
        credits, b2 = _avg_credits(station, "traffic", traffic.target_length_seconds)
        features.append(FeaturePlan("traffic_script", FEATURES["traffic_script"], count, usd, credits,
                                    f"{count} scheduled this month; cost per report from {b1 if b1 == b2 else 'estimates and history'}"))

    recent = Shoutout.objects.filter(station=station, created_at__gte=timezone.now() - timedelta(days=30), status__in=("voiced", "queued")).count()
    if recent:
        seconds = shoutout_settings_for(station).target_length_seconds
        usd, _ = _avg_openai_cost(station, "shoutout_script", round(seconds * WORDS_PER_SECOND))
        credits, _ = _avg_credits(station, "shoutout", seconds)
        features.append(FeaturePlan("shoutout_script", FEATURES["shoutout_script"], recent / 30 * days, usd, credits,
                                    f"{recent} made in the last 30 days"))
    return features


def summary(station, now=None):
    """Everything the Costs page shows."""
    now = now or timezone.now()
    budget = budget_for(station)
    start, end, elapsed, days = period(station, now)
    used = spent(station, now)
    features = plan(station, now)
    month_usd = sum(f.per_month * f.openai_each for f in features)
    month_credits = sum(f.per_month * f.credits_each for f in features)
    remaining_fraction = 1 - elapsed
    projected_usd = used["openai_usd"] + month_usd * remaining_fraction
    projected_credits = used["elevenlabs_credits"] + month_credits * remaining_fraction
    out = {
        "period": {"start": start.isoformat(), "end": end.isoformat(), "elapsed": round(elapsed, 4), "days": days},
        "budget": {"openai_monthly_usd": float(budget.openai_monthly_usd) if budget.openai_monthly_usd is not None else None,
                   "elevenlabs_monthly_credits": budget.elevenlabs_monthly_credits,
                   "openai_payg": budget.openai_payg, "elevenlabs_payg": budget.elevenlabs_payg},
        "spent": {"openai_usd": round(used["openai_usd"], 4), "elevenlabs_credits": round(used["elevenlabs_credits"])},
        "full_month": {"openai_usd": round(month_usd, 2), "elevenlabs_credits": round(month_credits)},
        "projected": {"openai_usd": round(projected_usd, 2), "elevenlabs_credits": round(projected_credits)},
        "features": [f.as_dict() for f in features],
        "pacing": {k: pacing_state(station, k, now) for k in ("openai", "elevenlabs")},
    }
    out["suggestions"] = suggestions(station, out, features)
    return out


# ---------------------------------------------------------------------------
# Enforcement
# ---------------------------------------------------------------------------

def _limits(station, kind):
    budget = budget_for(station)
    if kind == "openai":
        return (float(budget.openai_monthly_usd) if budget.openai_monthly_usd is not None else None), budget.openai_payg
    return budget.elevenlabs_monthly_credits, budget.elevenlabs_payg


def pacing_state(station, kind, now=None):
    """'no budget' | 'on track' | 'paced' (automatic work held back) |
    'used' (budget used, paid calls stop) | 'payg' (used, carrying on)."""
    limit, payg = _limits(station, kind)
    if limit is None:
        return "no budget"
    used = spent(station, now)["openai_usd" if kind == "openai" else "elevenlabs_credits"]
    if used >= limit:
        return "payg" if payg else "used"
    _, _, elapsed, days = period(station, now)
    allowed = limit * elapsed + limit / days
    return "paced" if used > allowed else "on track"


def check(station, kind, amount, automatic, now=None):
    """Raise BudgetExceeded if spending ``amount`` (USD or credits) now is not
    allowed. Automatic work is paced; any work stops when the budget is used
    (unless pay-as-you-go)."""
    limit, payg = _limits(station, kind)
    if limit is None:
        return
    used = spent(station, now)["openai_usd" if kind == "openai" else "elevenlabs_credits"]
    name = "OpenAI" if kind == "openai" else "ElevenLabs"
    if (used >= limit or used + amount > limit) and not payg:
        raise BudgetExceeded(f"This month's {name} budget is used. Raise it, or switch on pay-as-you-go, on the Costs page.")
    if automatic and not (used >= limit and payg):
        _, _, elapsed, days = period(station, now)
        allowed = limit * elapsed + limit / days
        if used + amount > allowed:
            raise BudgetExceeded(f"Held back so the {name} budget lasts the month (spent {used:,.2f} of {limit:,.2f}, "
                                 f"{elapsed:.0%} of the month gone).")


def note_held_back(station, category, message):
    """Log a held-back item to the System log, at most once an hour per feature."""
    from django.core.cache import cache
    from core.models import SystemEvent
    if cache.add(f"budget-held:{station.pk}:{category}", 1, 3600):
        SystemEvent.objects.create(station=station, category=category, level="info", message=message[:500])


def check_item(station, purpose, automatic):
    """Budget check for one script + voice of the given purpose."""
    seconds = 15
    if purpose == "dj_link":
        from presenters.links import settings_for
        seconds = settings_for(station).target_length_seconds
    elif purpose == "traffic_script":
        from traffic.services import settings_for
        seconds = settings_for(station).target_length_seconds
    elif purpose == "shoutout_script":
        from shoutouts.services import settings_for
        seconds = settings_for(station).target_length_seconds
    usd, _ = _avg_openai_cost(station, purpose, round(seconds * WORDS_PER_SECOND))
    credits, _ = _avg_credits(station, VOICE_KIND[purpose], seconds)
    check(station, "openai", usd, automatic)
    from .services import elevenlabs_configured
    if elevenlabs_configured(station):
        check(station, "elevenlabs", credits, automatic)


# ---------------------------------------------------------------------------
# Suggestions
# ---------------------------------------------------------------------------

def suggestions(station, data, features):
    from presenters.links import settings_for as link_settings_for
    from traffic.services import settings_for as traffic_settings_for
    tips = []
    budget = data["budget"]
    _, _, elapsed, days = period(station)
    for kind, limit, month, used, unit in (
        ("OpenAI", budget["openai_monthly_usd"], data["full_month"]["openai_usd"], data["spent"]["openai_usd"], "$"),
        ("ElevenLabs", budget["elevenlabs_monthly_credits"], data["full_month"]["elevenlabs_credits"], data["spent"]["elevenlabs_credits"], "credits"),
    ):
        if limit is None or month <= 0:
            continue
        fmt = (lambda v: f"${v:,.2f}") if unit == "$" else (lambda v: f"{v:,.0f} credits")
        if month <= limit:
            tips.append(f"{kind}: your settings need about {fmt(month)} a month, within your {fmt(limit)} budget.")
            continue
        factor = limit / month
        tips.append(f"{kind}: your settings need about {fmt(month)} a month but the budget is {fmt(limit)} "
                    f"({month / limit:.1f}x). Without changes, automatic links and traffic will be held back to make it last.")
        key = "credits_month" if unit == "credits" else "openai_usd_month"
        biggest = max(features, key=lambda f: f.as_dict()[key])
        others = sum(f.as_dict()[key] for f in features if f is not biggest)
        share = max(0.0, limit - others) / max(biggest.as_dict()[key], 1e-9)
        if biggest.key == "dj_link":
            links = link_settings_for(station)
            if share <= 0:
                tips.append("Turn AI DJ links off, or raise the budget: the other features already use it.")
            else:
                n = math.ceil(links.every_n_songs / share)
                cap = max(1, math.floor(links.max_per_hour * share))
                tips.append(f"AI DJ: link every {n} songs instead of {links.every_n_songs}, or cap at {cap} per hour "
                            f"instead of {links.max_per_hour}.")
                if unit == "credits":
                    secs = max(5, math.floor(links.target_length_seconds * share))
                    tips.append(f"AI DJ: or shorten links to {secs} seconds (ElevenLabs credits follow script length).")
        elif biggest.key == "traffic_script":
            traffic = traffic_settings_for(station)
            tips.append(f"Traffic: schedule about {max(0, math.floor(biggest.per_month * share)):,} reports a month instead of "
                        f"{biggest.per_month:,.0f}, e.g. fewer times per hour or shorter active hours"
                        + (f", or shorten reports from {traffic.target_length_seconds}s." if unit == "credits" else "."))
        else:
            tips.append("Shoutouts are the largest cost: make fewer, or shorten them.")
        if factor < 0.5:
            tips.append(f"Alternatively raise the {kind} budget to about {fmt(month)} a month.")
    if not tips:
        month = data["full_month"]
        tips.append(f"Your current settings need about ${month['openai_usd']:,.2f} of OpenAI and "
                    f"{month['elevenlabs_credits']:,} ElevenLabs credits a month. Set monthly budgets and the system "
                    "will pace itself to them and suggest changes.")
    return tips
