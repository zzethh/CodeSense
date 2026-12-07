import unittest

from app.inventory import InsufficientStockError
from app.services import OrderService


class FakeDb:
    def execute(self, sql, params=()):
        raise NotImplementedError


class TestOrders(unittest.TestCase):
    def test_create_order_out_of_stock(self):
        with self.assertRaises(InsufficientStockError):
            OrderService(FakeDb()).create_order(1, [{"sku": "SKU-1042", "quantity": 5}])
