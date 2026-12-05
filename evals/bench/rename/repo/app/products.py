"""Products."""
import app.utils


def count_products():
    return app.utils.get_conn().run("select count(*) from products")
