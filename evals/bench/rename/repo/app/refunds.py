"""Refunds."""
from app import utils


def count_refunds():
    conn = utils.get_conn()
    return conn.run("select count(*) from refunds")
