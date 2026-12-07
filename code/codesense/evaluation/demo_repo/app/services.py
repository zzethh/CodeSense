"""Order workflow."""
from .inventory import InsufficientStockError, InventoryService


class OrderService:
    """Creates and cancels customer orders."""

    def __init__(self, db):
        self.db = db
        self.inventory = InventoryService(db)

    def create_order(self, user_id: int, items: list) -> int:
        """Reserve stock for every item, then insert the order row and return its id."""
        for item in items:
            self.inventory.reserve(item["sku"], item["quantity"])
        cur = self.db.execute("INSERT INTO orders (user_id, status) VALUES (?, 'NEW')", (user_id,))
        return cur.lastrowid

    def get_order(self, order_id: int):
        """Return one order row or None."""
        return self.db.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
