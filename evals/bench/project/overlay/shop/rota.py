"""The support desk's rota. A shift's start and end are the desk's own wall time, as the rota tool writes them
(DESIGN.md, "The support desk"): a shift is {"desk": "eu" or "us", "start": "2025-03-14 08:00", "end": "2025-03-14
16:00"}."""
from shop import stamps


def covers(shift, hour):
    """True when the shift is on at that hour of its own day."""
    return stamps.hour_of(shift["start"]) <= hour < stamps.hour_of(shift["end"])


def shift_day(shift):
    return stamps.day_of(shift["start"])


def weekend_shift(shift):
    return stamps.weekday_of(shift["start"]) >= 5
