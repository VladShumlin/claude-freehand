"""Exports."""
from app.utils import get_conn as conn_for_exports, slug


def count_exports():
    """Count exports rows, through get_conn's shared connection."""
    return conn_for_exports().run("select count(*) from " + slug("exports"))
