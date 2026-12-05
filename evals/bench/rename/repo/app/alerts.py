"""Alerts."""
from app import utils


def count_alerts():
    conn = utils.get_conn()
    return conn.run("select count(*) from alerts")
