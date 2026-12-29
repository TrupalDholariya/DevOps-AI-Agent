import time
import httpx


def run() -> None:
    with httpx.Client(base_url="http://127.0.0.1:8001", timeout=10, trust_env=False) as client:
        while True:
            try:
                for route in ("/products/1", "/shipping/estimate", "/search"):
                    client.get(route)
                cart = client.post("/cart/items", json={"product_id": 1})
                if cart.is_success:
                    client.post("/checkout", json={"cart_id": cart.json()["cart_id"]})
            except httpx.TransportError:
                pass  # Service interruptions are expected during fault tests.
            time.sleep(.6)


if __name__ == "__main__":
    run()
