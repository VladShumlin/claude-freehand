"""Users."""
import app.utils


def count_users():
    return app.utils.get_conn().run("select count(*) from users")
