from dataclasses import dataclass

@dataclass(frozen=True)
class TrafficTimeline:
    handover_end: float
    reporter_start: float
    reporter_end: float
    bed_end: float
    return_start: float

def traffic_timeline(handover_duration, reporter_duration, solo_seconds=3.0, bed_fade=1.5):
    """Deterministic segment boundaries; no voice asset is ever sliced."""
    handover_end = max(0, float(handover_duration))
    reporter_start = handover_end + max(3.0, float(solo_seconds))
    reporter_end = reporter_start + max(0, float(reporter_duration))
    bed_end = reporter_end + max(0, float(bed_fade))
    return TrafficTimeline(handover_end, reporter_start, reporter_end, bed_end, bed_end)

def presenter_fits_intro(voice_duration, incoming_vocal_start, safety=0.3):
    return float(voice_duration) + float(safety) <= float(incoming_vocal_start)

