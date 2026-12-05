import unittest

from shop import pricing
from shop.cart import Cart


class CartTest(unittest.TestCase):
    def setUp(self):
        pricing.set_price_list({"pen": "1.50", "pad": "4.00"})

    def test_one_item(self):
        cart = Cart()
        cart.add("pen")
        self.assertEqual(len(cart.items), 1)

    def test_total(self):
        cart = Cart()
        cart.add("pen", 2)
        cart.add("pad")
        self.assertEqual(str(cart.total()), "7.00")
