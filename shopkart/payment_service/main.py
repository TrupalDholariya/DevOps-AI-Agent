import os
from fastapi import HTTPException
from pydantic import BaseModel, PositiveInt
from app.common import application, local

app = application("payment", "v1")


class Payment(BaseModel):
    cents: PositiveInt


@app.post("/pay")
def pay(payment: Payment) -> dict:
    if local() and os.getenv("PAYMENT_FAILURE") == "1":
        raise HTTPException(503, "Processor unavailable")
    return {"paid": True}

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000, access_log=False, log_level="warning")
