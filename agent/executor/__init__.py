"""Restart-only local ShopKart executor."""
import os


def enabled() -> bool:
    return os.getenv("EXECUTOR_ENABLED", "false") == "true"
