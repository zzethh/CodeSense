"""Inventory reservation."""


class InsufficientStockError(Exception):
    """Raised when a product does not have enough stock."""


class InventoryService:
    """Reads and updates product stock levels."""

    def __init__(self, db):
        self.db = db

    def reserve(self, sku: str, quantity: int) -> None:
        """Reserve stock for an order; raises InsufficientStockError when stock is too low."""
        cur = self.db.execute(f"SELECT stock FROM products WHERE sku = '{sku}'")
        row = cur.fetchone()
        if row is None or row[0] < quantity:
            raise InsufficientStockError(f"not enough stock for {sku}")
        self.db.execute("UPDATE products SET stock = stock - ? WHERE sku = ?", (quantity, sku))
