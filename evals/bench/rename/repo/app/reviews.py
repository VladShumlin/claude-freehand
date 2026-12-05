"""Reviews."""
from app.utils import get_conn


def count_reviews():
    return get_conn().run("select count(*) from reviews")
