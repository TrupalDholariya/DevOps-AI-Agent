import json

from fastapi import FastAPI, Response

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)


@app.post("/webhooks/alertmanager")
def receive(payload: dict) -> Response:
    print(json.dumps(payload, allow_nan=False), flush=True)
    return Response(status_code=204)
