"""Billing."""
from app.utils import get_conn


def count_billing():
    return get_conn().run("select count(*) from billing")
