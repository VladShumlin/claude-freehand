import unittest

from shop import pricing
from shop.cart import Cart


class SaleTest(unittest.TestCase):
    def setUp(self):
        pricing.set_price_list({"pen": "1.00", "pad": "3.00"})

    def test_sale_total(self):
        cart = Cart()
        cart.add("pad", 2)
        self.assertEqual(str(cart.total()), "6.00")
