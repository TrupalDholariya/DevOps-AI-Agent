import os
from sqlalchemy.engine import Engine
from sqlalchemy import Column, ForeignKey, Integer, MetaData, String, Table, URL, create_engine

metadata = MetaData()
products = Table("products", metadata, Column("id", Integer, primary_key=True),
                 Column("name", String, nullable=False), Column("cents", Integer, nullable=False))
carts = Table("carts", metadata, Column("id", String, primary_key=True))
items = Table("cart_items", metadata,
              Column("cart_id", ForeignKey("carts.id"), primary_key=True),
              Column("product_id", ForeignKey("products.id"), primary_key=True),
              Column("quantity", Integer, nullable=False))
orders = Table("orders", metadata, Column("id", Integer, primary_key=True),
               Column("cart_id", ForeignKey("carts.id")), Column("total", Integer, nullable=False))
lines = Table("order_items", metadata,
              Column("order_id", ForeignKey("orders.id"), primary_key=True),
              Column("product_id", ForeignKey("products.id"), primary_key=True),
              Column("quantity", Integer, nullable=False), Column("cents", Integer, nullable=False))


def database() -> Engine:
    url = URL.create("postgresql+psycopg", username="shop", password=os.environ["DB_PASSWORD"],
                     host="db", database="shop")
    return create_engine(url, pool_pre_ping=True, hide_parameters=True,
                         connect_args={"connect_timeout": 2})
