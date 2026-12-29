"""ShopKart service ownership rules, version 1."""

def affected_service(labels: dict[str, str], fingerprint: str) -> str:
    if labels["alertname"] == "DatabaseConnectionFailure":
        return "database"
    instance = labels.get("instance")
    if instance == "payment:8000":
        return "payment"
    if instance == "api:8000":
        return "payment" if labels.get("route") == "/checkout" else "api"
    return f"instance:{instance}" if instance else f"unknown:{fingerprint}"
