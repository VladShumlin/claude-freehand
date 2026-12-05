"""Suppliers."""
from app import utils


def count_suppliers():
    conn = utils.get_conn()
    return conn.run("select count(*) from suppliers")
