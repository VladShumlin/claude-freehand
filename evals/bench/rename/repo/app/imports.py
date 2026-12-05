"""Imports."""
import app.utils


def count_imports():
    return app.utils.get_conn().run("select count(*) from imports")
