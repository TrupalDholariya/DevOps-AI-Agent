VERSION = "v2"


def detail(product: dict) -> dict:
    # Regression: the database stores cents, not price.
    return {**product, "display_price": product["price"] / 100}
