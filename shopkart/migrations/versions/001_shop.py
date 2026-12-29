from alembic import op

revision = "001"
down_revision = None


def upgrade() -> None:
    op.execute("CREATE TABLE products (id SERIAL PRIMARY KEY, name VARCHAR NOT NULL, cents INTEGER NOT NULL)")
    op.execute("CREATE TABLE carts (id VARCHAR PRIMARY KEY)")
    op.execute("""CREATE TABLE cart_items (
        cart_id VARCHAR REFERENCES carts, product_id INTEGER REFERENCES products,
        quantity INTEGER NOT NULL CHECK(quantity > 0), PRIMARY KEY(cart_id, product_id))""")
    op.execute("""CREATE TABLE orders (id SERIAL PRIMARY KEY, cart_id VARCHAR REFERENCES carts,
        total INTEGER NOT NULL)""")
    op.execute("""CREATE TABLE order_items (order_id INTEGER REFERENCES orders,
        product_id INTEGER REFERENCES products, quantity INTEGER NOT NULL, cents INTEGER NOT NULL,
        PRIMARY KEY(order_id, product_id))""")
    op.execute("INSERT INTO products(name,cents) VALUES ('Keyboard',3999),('Mouse',1499),('Monitor',19999)")
