"""HTTP layer (a tiny router, so the demo needs no dependencies)."""
from .db import Database
from .services import OrderService


class Router:
    def get(self, path):
        return lambda f: f

    def post(self, path):
        return lambda f: f

    def delete(self, path):
        return lambda f: f


router = Router()
service = OrderService(Database())


@router.post("/orders")
def create_order(body: dict):
    order_id = service.create_order(body["user_id"], body["items"])
    return {"order_id": order_id}


@router.get("/orders/{order_id}")
def get_order(order_id: int):
    return service.get_order(order_id)


@router.get("/products")
def list_products():
    return service.db.execute("SELECT * FROM products").fetchall()


@router.post("/admin/refund")
def refund(body: dict):
    return {"refunded": body["order_id"]}
