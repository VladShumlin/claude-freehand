"""Taxes."""
from app import utils


def count_taxes():
    conn = utils.get_conn()
    return conn.run("select count(*) from taxes")
