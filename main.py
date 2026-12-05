from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Annotated
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from uuid import UUID

from fastapi import Depends, FastAPI, HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

from .forecast_model import analyze_sales_dataset


LOGGER = logging.getLogger(__name__)
MAX_BODY_BYTES = 32 * 1024 * 1024
ColumnName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]
Cell = Annotated[str, StringConstraints(max_length=4096)] | int | float | bool | None


class ForecastRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    fileName: Annotated[str, StringConstraints(max_length=255)] | None = None
    columns: list[ColumnName] = Field(default_factory=list, max_length=64)
    rows: list[Annotated[dict[ColumnName, Cell], Field(max_length=64)]] = Field(min_length=1, max_length=100_000)

    @field_validator("columns")
    @classmethod
    def unique_columns(cls, columns: list[str]) -> list[str]:
        if len(set(columns)) != len(columns):
            raise ValueError("Column names must be unique.")
        return columns

    @field_validator("rows")
    @classmethod
    def bounded_schema(cls, rows):
        column_names = set()
        for row in rows:
            column_names.update(row)
            if len(column_names) > 64:
                raise ValueError("Use at most 64 distinct columns across all rows.")
            if any(type(value) in (int, float) and abs(value) > 10**15 for value in row.values()):
                raise ValueError("Numeric cells must be within the supported range.")
        return rows


class ForecastResponse(BaseModel):
    sourceLabel: str
    categories: list[dict]
    categoryDetails: dict[str, dict]
    productsByRevenue: list[dict]
    productsByUnits: list[dict]
    productDetails: dict[str, dict]
    ranges: dict[str, dict]
    summary: dict
    error: dict
    stockRisks: list[dict]
    reorder: dict
    seasonality: dict
    businessExplanation: str
    businessDrivers: list[str]
    comparisonRows: list[dict]
    evaluation: dict
    customerSegmentation: dict
    modelInfo: dict


class LimitForecastBody:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] != "POST" or scope["path"].rstrip("/") != "/api/forecast/analyze":
            return await self.app(scope, receive, send)
        headers = dict(scope["headers"])
        content_type = headers.get(b"content-type", b"").split(b";", 1)[0].strip().lower()
        if content_type != b"application/json":
            return await JSONResponse({"detail": "Send an application/json request."}, status_code=415)(scope, receive, send)
        body = bytearray()
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            chunk = message.get("body", b"")
            if len(body) + len(chunk) > MAX_BODY_BYTES:
                return await JSONResponse({"detail": "Forecast request exceeds 32 MiB."}, status_code=413)(scope, receive, send)
            body.extend(chunk)
            if not message.get("more_body", False):
                break

        async def replay():
            if body:
                payload = bytes(body)
                body.clear()
                return {"type": "http.request", "body": payload, "more_body": False}
            return {"type": "http.request", "body": b"", "more_body": False}

        return await self.app(scope, replay, send)


app = FastAPI(title="AIRE Forecast API", version="1.0.0")
app.add_middleware(LimitForecastBody)
bearer = HTTPBearer(auto_error=False)


@app.exception_handler(RequestValidationError)
async def invalid_request(_request, _error):
    # Avoid echoing private cell values in validation responses.
    return JSONResponse({"detail": "Send up to 100,000 records with at most 64 columns and scalar sales values."}, status_code=422)


def get_workspace(credentials: HTTPAuthorizationCredentials | None = Depends(bearer)) -> str:
    if credentials is None:
        raise HTTPException(401, "Sign in to generate a forecast.", headers={"WWW-Authenticate": "Bearer"})

    project_url = os.environ.get("VITE_SUPABASE_URL", "").rstrip("/")
    public_key = os.environ.get("VITE_SUPABASE_ANON_KEY")
    if not project_url or not public_key:
        raise HTTPException(503, "Workspace sign-in is unavailable. Contact your AIRE administrator.")

    request = Request(
        f"{project_url}/auth/v1/user",
        headers={"apikey": public_key, "Authorization": f"Bearer {credentials.credentials}"},
    )
    try:
        with urlopen(request, timeout=5) as response:
            user_id = UUID(json.load(response)["id"])
    except HTTPError as error:
        if error.code in (400, 401, 403):
            raise HTTPException(401, "Your session has expired. Sign in again.", headers={"WWW-Authenticate": "Bearer"}) from error
        raise HTTPException(503, "Sign-in verification is temporarily unavailable.") from error
    except (URLError, TimeoutError, KeyError, TypeError, ValueError) as error:
        raise HTTPException(503, "Sign-in verification is temporarily unavailable.") from error
    return f"{project_url}:{user_id}"

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://127.0.0.1:5173", "http://localhost:5173"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/api/forecast/analyze", response_model=ForecastResponse)
def analyze_forecast(request: ForecastRequest, workspace: str = Depends(get_workspace)) -> dict:
    try:
        result = analyze_sales_dataset(request.model_dump(), workspace=workspace)
    except ValueError as error:
        LOGGER.info("Sales dataset could not be processed: %s", type(error).__name__)
        raise HTTPException(422, "Check the date range, unique headers and numeric sales values.") from error
    if "modelCache" not in result["modelInfo"]:
        raise HTTPException(422, "Include valid sale dates and positive sales quantities or revenue.")
    return result


frontend_dir = Path(__file__).resolve().parents[1] / "dist"
if frontend_dir.is_dir():
    app.mount("/", StaticFiles(directory=frontend_dir, html=True), name="frontend")


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("backend.main:app", host="127.0.0.1", port=8000, reload=False)
