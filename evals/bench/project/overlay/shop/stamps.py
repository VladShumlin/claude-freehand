"""Wall-clock stamps, 'YYYY-MM-DD HH:MM', the form the shop's own tools write times in."""
from datetime import datetime

FORMAT = "%Y-%m-%d %H:%M"


def parse(stamp):
    return datetime.strptime(stamp, FORMAT)


def day_of(stamp):
    """'YYYY-MM-DD'."""
    return parse(stamp).strftime("%Y-%m-%d")


def hour_of(stamp):
    return parse(stamp).hour


def weekday_of(stamp):
    """0 for Monday to 6 for Sunday."""
    return parse(stamp).weekday()
