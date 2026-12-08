from fastapi import FastAPI
from pydantic import ValidationError
from fastapi import HTTPException
from mars.app.services.query_service import QueryService

app = FastAPI(title="MARS", description="Evidence-governed deterministic analytical services")


@app.get("/health")
def health():
    return {"status": "ok", "roles": 6, "execution": "packet_scoped"}


@app.post("/query")
def query(packet: dict):
    try:
        return QueryService().run_query(packet)
    except (ValidationError, ValueError, TypeError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
