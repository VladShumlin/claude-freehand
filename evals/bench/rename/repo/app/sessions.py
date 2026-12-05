"""Sessions."""
from app.utils import get_conn


def count_sessions():
    return get_conn().run("select count(*) from sessions")
