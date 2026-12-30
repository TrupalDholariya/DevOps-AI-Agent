"""ShopKart dependencies for restart eligibility. Only code declares edges."""
from agent.evidence.common import SERVICES

REQUIRED = {"api": ("database",), "database": (), "payment": ()}
ROUTE_REQUIRED = {("api", "/checkout"): ("payment",)}


def dependencies(service: str, routes: set[str]) -> list[str]:
    found: set[str] = set()

    def visit(name: str, path: set[str]) -> None:
        if name not in SERVICES or name not in REQUIRED or name in path:
            raise ValueError("Unknown or cyclic ShopKart dependency")
        direct = set(REQUIRED[name])
        for route in routes:
            direct.update(ROUTE_REQUIRED.get((name, route), ()))
        for child in direct:
            visit(child, path | {name})
            found.add(child)

    visit(service, set())
    return sorted(found)


def healthy(state: dict) -> bool:
    return state.get("status") == "running" and state.get("health") == "healthy"


def connected(data: dict) -> bool:
    check = data.get("health")
    return (isinstance(check, (list, tuple)) and len(check) == 2 and check[0] is True
            and check[1] == "on" and data.get("reachable") is not False)
