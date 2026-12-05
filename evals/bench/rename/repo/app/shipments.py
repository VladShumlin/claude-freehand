"""Shipments."""
from app.utils import get_conn as conn_for_shipments, slug


def count_shipments():
    """Count shipments rows, through get_conn's shared connection."""
    return conn_for_shipments().run("select count(*) from " + slug("shipments"))
