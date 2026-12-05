"""Payments."""
from app.utils import get_conn


def count_payments():
    return get_conn().run("select count(*) from payments")
