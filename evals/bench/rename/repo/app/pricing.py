"""Pricing."""
from app import utils


def count_pricing():
    conn = utils.get_conn()
    return conn.run("select count(*) from pricing")
