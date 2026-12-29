import os
import time
from pathlib import Path
from uuid import UUID, uuid4

import httpx
from fastapi import HTTPException, Request
from pydantic import BaseModel, Field, PositiveInt
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.engine import Connection

from .common import application, local
from .metrics import db_up
from .db import carts, database, items, lines, orders, products
from .release import VERSION, detail

app = application("shopkart", VERSION)
engine = database()


class CartItem(BaseModel):
    cart_id: UUID = Field(default_factory=uuid4)
    product_id: PositiveInt
    quantity: int = Field(default=1, ge=1, le=100)


class Checkout(BaseModel):
    cart_id: UUID


@app.get("/health/ready")
def ready() -> dict:
    try:
        with engine.connect() as db:
            db.execute(select(1))
    except Exception:
        db_up.set(0)
        raise
    db_up.set(1)
    return {"status": "ready"}


@app.get("/version")
def version() -> dict:
    return {"version": VERSION}


@app.get("/products")
def listing() -> list[dict]:
    with engine.connect() as db:
        return [dict(row) for row in db.execute(select(products).order_by(products.c.id)).mappings()]


@app.get("/products/{product_id}")
def product(product_id: int) -> dict:
    with engine.connect() as db:
        row = db.execute(select(products).where(products.c.id == product_id)).mappings().first()
        if not row:
            raise HTTPException(404, "Unknown product")
        return detail(dict(row))


@app.get("/search")
def search(q: str = "") -> list[dict]:
    if local() and os.getenv("RUNTIME_PROFILE") == "1":
        time.sleep(5)
    return [p for p in listing() if q.casefold() in p["name"].casefold()]


def cart(db: Connection, key: str, lock: bool = False) -> dict:
    query = select(carts).where(carts.c.id == key)
    if db.scalar(query.with_for_update() if lock else query) is None:
        raise HTTPException(404, "Unknown cart")
    contents = select(items.c.product_id, items.c.quantity, products.c.cents).select_from(
        items.join(products)).where(items.c.cart_id == key)
    rows = [dict(row) for row in db.execute(contents).mappings()]
    return {"cart_id": key, "items": rows, "total": sum(i["quantity"]*i["cents"] for i in rows)}


@app.post("/cart/items")
def add(item: CartItem) -> dict:
    key = str(item.cart_id)
    with engine.begin() as db:
        if not db.scalar(select(products.c.id).where(products.c.id == item.product_id)):
            raise HTTPException(404, "Unknown product")
        db.execute(insert(carts).values(id=key).on_conflict_do_nothing())
        cart(db, key, lock=True)
        db.execute(insert(items).values(cart_id=key, product_id=item.product_id,
                                        quantity=item.quantity).on_conflict_do_update(
            index_elements=["cart_id", "product_id"], set_={"quantity": items.c.quantity + item.quantity}))
        return cart(db, key)


@app.get("/cart/{cart_id}")
def read_cart(cart_id: UUID) -> dict:
    with engine.connect() as db:
        return cart(db, str(cart_id))


@app.delete("/cart/{cart_id}/items/{product_id}")
def remove(cart_id: UUID, product_id: int) -> dict:
    with engine.begin() as db:
        key = str(cart_id)
        cart(db, key, lock=True)
        db.execute(items.delete().where(items.c.cart_id == key, items.c.product_id == product_id))
        return cart(db, key)


@app.get("/shipping/estimate")
def shipping(request: Request) -> dict:
    region = "ZZ" if local() and os.getenv("RUNTIME_PROFILE") == "3" else os.getenv("SHIPPING_REGION", "US")
    if region != "US":
        request.state.event.update(error="No shipping rates for destination")
        raise HTTPException(500, "Shipping estimate unavailable")
    return {"cents": 500}


@app.post("/checkout")
def checkout(payload: Checkout, request: Request) -> dict:
    key = str(payload.cart_id)
    with engine.begin() as db:
        current = cart(db, key, lock=True)
        if not current["items"]:
            raise HTTPException(409, "Empty cart")
        try:
            result = httpx.post("http://payment:8000/pay", json={"cents": current["total"]},
                                headers={"X-Request-ID": request.state.request_id},
                                timeout=3, trust_env=False)
            result.raise_for_status()
            if result.json() != {"paid": True}:
                raise ValueError("Invalid payment result")
        except (httpx.HTTPError, ValueError) as exc:
            request.state.event.update(dependency="payment", error=type(exc).__name__)
            raise HTTPException(502, "Payment failed") from exc
        oid = db.scalar(orders.insert().values(cart_id=key, total=current["total"]).returning(orders.c.id))
        db.execute(lines.insert(), [dict(row, order_id=oid) for row in current["items"]])
        db.execute(items.delete().where(items.c.cart_id == key))
        return {"order_id": oid, "total": current["total"]}


@app.get("/orders/{order_id}")
def order(order_id: int) -> dict:
    with engine.connect() as db:
        row = db.execute(select(orders).where(orders.c.id == order_id)).mappings().first()
        if not row:
            raise HTTPException(404, "Unknown order")
        return {**row, "items": [dict(i) for i in db.execute(
            select(lines).where(lines.c.order_id == order_id)).mappings()]}


@app.get("/reports/sales")
def sales() -> dict:
    if local() and os.getenv("RUNTIME_PROFILE") == "2":
        limit = Path("/sys/fs/cgroup/memory.max")
        if not Path("/.dockerenv").exists() or not limit.exists() or limit.read_text().strip() != "268435456":
            raise HTTPException(409, "Requires isolated 256 MiB container")
        # Retain bounded blocks until the container hits its hard limit.
        current = limit.with_name("memory.current")
        blocks = []
        while len(blocks) < 280 and int(current.read_text()) < 220 * 1024**2:
            blocks.append(bytearray(1024**2))
        time.sleep(26)
        blocks.extend(bytearray(1024**2) for _ in range(280 - len(blocks)))
        raise HTTPException(500, f"Unexpected allocation of {len(blocks)} blocks")
    with engine.connect() as db:
        return {"total": db.scalar(select(func.sum(orders.c.total))) or 0}


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000, access_log=False, log_level="warning")
