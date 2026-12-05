"""Orders."""
from app.utils import get_conn


def count_orders():
    return get_conn().run("select count(*) from orders")
