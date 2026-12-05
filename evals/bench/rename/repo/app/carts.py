"""Carts."""
from app.utils import get_conn


def count_carts():
    return get_conn().run("select count(*) from carts")
