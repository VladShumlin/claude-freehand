"""Warehouses."""
from app.utils import get_conn as conn_for_warehouses, slug


def count_warehouses():
    """Count warehouses rows, through get_conn's shared connection."""
    return conn_for_warehouses().run("select count(*) from " + slug("warehouses"))
