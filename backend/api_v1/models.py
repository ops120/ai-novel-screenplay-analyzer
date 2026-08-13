"""v1 Model management API.

Routes:
  GET    /v1/models            — list all active models (never exposes api_key)
  POST   /v1/models            — create a new model (api_key encrypted at rest)
  GET    /v1/models/{id}       — get a single model
  PATCH  /v1/models/{id}       — update a model (missing api_key → keep existing)
  DELETE /v1/models/{id}       — soft-delete (set archived_at)
  POST   /v1/models/{id}:test  — test model connectivity (15s timeout)
"""

from __future__ import annotations

import asyncio
import json
import sys
import os
from typing import Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field

# Ensure backend/ is on the path.
_HERE = os.path.dirname(os.path.abspath(__file__))
_BACKEND = os.path.dirname(_HERE)
if _BACKEND not in sys.path:
    sys.path.insert(0, _BACKEND)

from services import model_service

router = APIRouter(prefix="/models", tags=["models-v1"])


# ---------------------------------------------------------------------------
# Request / Response schemas
# ---------------------------------------------------------------------------

class ModelCreate(BaseModel):
    model_config = ConfigDict(extra="ignore")
    name: str = Field(..., max_length=100)
    protocol: str = Field(..., max_length=32)
    api_key: str = Field(..., min_length=1, max_length=512)
    base_url: str = Field(..., max_length=512)
    model_id: str = Field(..., max_length=200)
    is_default: bool = False


class ModelUpdate(BaseModel):
    model_config = ConfigDict(extra="ignore")
    name: Optional[str] = Field(None, max_length=100)
    protocol: Optional[str] = Field(None, max_length=32)
    api_key: Optional[str] = Field(None, max_length=512)
    base_url: Optional[str] = Field(None, max_length=512)
    model_id: Optional[str] = Field(None, max_length=200)
    is_default: Optional[bool] = None


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

@router.get("")
def list_models():
    try:
        return model_service.list_models()
    except Exception as e:
        # Defensive: encrypt_ciphertext mismatch or DB schema drift. Return a
        # structured 500 instead of letting an unhandled OperationalError
        # bubble up — clients (e.g. test-connection probes) should get a
        # clear "cannot read models" signal rather than an opaque 500.
        raise HTTPException(
            status_code=500,
            detail={"error": "models_unavailable", "message": str(e)[:300]},
        )


@router.post("", status_code=201)
def create_model(body: ModelCreate):
    try:
        return model_service.create_model(body.model_dump())
    except ValueError as e:
        raise HTTPException(status_code=422, detail={"error": str(e)})
    except RuntimeError as e:
        raise HTTPException(status_code=500, detail={"error": "encryption_error", "message": str(e)})


@router.get("/{model_id}")
def get_model(model_id: str):
    try:
        return model_service.get_model(model_id)
    except ValueError:
        raise HTTPException(status_code=404, detail={"error": "model_not_found"})


@router.patch("/{model_id}")
def update_model(model_id: str, body: ModelUpdate):
    data = {k: v for k, v in body.model_dump().items() if v is not None}
    try:
        return model_service.update_model(model_id, data)
    except ValueError as e:
        msg = str(e)
        if "not found" in msg:
            raise HTTPException(status_code=404, detail={"error": "model_not_found", "message": msg})
        if "archived" in msg:
            raise HTTPException(status_code=410, detail={"error": "model_archived", "message": msg})
        raise HTTPException(status_code=422, detail={"error": str(e)})
    except RuntimeError as e:
        raise HTTPException(status_code=500, detail={"error": "encryption_error", "message": str(e)})


@router.delete("/{model_id}")
def delete_model(model_id: str):
    try:
        return model_service.delete_model(model_id)
    except ValueError:
        raise HTTPException(status_code=404, detail={"error": "model_not_found"})


@router.post("/{model_id}:test")
async def test_model(model_id: str):
    try:
        return await model_service.test_model(model_id)
    except ValueError:
        raise HTTPException(status_code=422, detail={
            "status": "error", "error": "model_not_found",
            "message": f"model_id={model_id!r} not found or archived",
        })
    except asyncio.TimeoutError:
        raise HTTPException(status_code=504, detail={
            "status": "error", "error": "timeout",
            "message": "model test exceeded 15s timeout",
        })
    except Exception as e:
        raise HTTPException(status_code=502, detail={
            "status": "error", "error": "upstream_error",
            "message": f"model test failed: {type(e).__name__}: {str(e)[:300]}",
        })
