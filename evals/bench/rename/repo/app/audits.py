"""Audits."""
import app.utils


def count_audits():
    return app.utils.get_conn().run("select count(*) from audits")
