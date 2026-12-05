"""Reports."""
from app.utils import get_conn as conn_for_reports, slug


def count_reports():
    """Count reports rows, through get_conn's shared connection."""
    return conn_for_reports().run("select count(*) from " + slug("reports"))
