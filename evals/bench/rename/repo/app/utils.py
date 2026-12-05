"""Shared helpers."""
__all__ = ["get_conn", "slug"]

_conn = None


class Connection:
    def __init__(self):
        self.queries = []

    def run(self, sql):
        self.queries.append(sql)
        return len(self.queries)


def get_conn():
    """The process's one connection, made on first use."""
    global _conn
    if _conn is None:
        _conn = Connection()
    return _conn


def slug(text):
    return "-".join(text.lower().split())
