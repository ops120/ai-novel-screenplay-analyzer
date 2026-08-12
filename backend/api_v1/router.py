"""Aggregate v1 API router."""

from fastapi import APIRouter

from api_v1.clients import router as clients_router

router = APIRouter()
router.include_router(clients_router)
