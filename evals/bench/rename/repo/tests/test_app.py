import importlib
import unittest

NAMES = ['orders', 'invoices', 'customers', 'products', 'carts', 'refunds', 'shipments', 'coupons', 'reviews', 'suppliers', 'warehouses', 'returns', 'payments', 'taxes', 'reports', 'audits', 'sessions', 'alerts', 'exports', 'imports', 'billing', 'pricing', 'stock', 'users']


class App(unittest.TestCase):
    def test_every_count(self):
        for n in NAMES:
            mod = importlib.import_module(f"app.{n}")
            self.assertIsInstance(getattr(mod, f"count_{n}")(), int)

    def test_plugins(self):
        from app import plugins
        self.assertEqual(plugins.helper("slug")("A B"), "a-b")
        self.assertIsNotNone(plugins.helper("connection")())
