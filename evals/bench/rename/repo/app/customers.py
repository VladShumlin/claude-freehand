"""Customers."""
from app.utils import get_conn as conn_for_customers, slug


def count_customers():
    """Count customers rows, through get_conn's shared connection."""
    return conn_for_customers().run("select count(*) from " + slug("customers"))
