"""Returns."""
import app.utils


def count_returns():
    return app.utils.get_conn().run("select count(*) from returns")
