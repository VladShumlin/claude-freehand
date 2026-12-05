"""Late-bound helpers, looked up by name from configuration."""
from app import utils

HELPERS = {"connection": "get_conn", "slug": "slug"}


def helper(kind):
    return getattr(utils, HELPERS[kind])
