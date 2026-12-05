"""Invoices."""
from app import utils


def count_invoices():
    conn = utils.get_conn()
    return conn.run("select count(*) from invoices")
