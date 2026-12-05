"""Stock."""
from app.utils import get_conn as conn_for_stock, slug


def count_stock():
    """Count stock rows, through get_conn's shared connection."""
    return conn_for_stock().run("select count(*) from " + slug("stock"))
