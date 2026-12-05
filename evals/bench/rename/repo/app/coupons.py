"""Coupons."""
import app.utils


def count_coupons():
    return app.utils.get_conn().run("select count(*) from coupons")
