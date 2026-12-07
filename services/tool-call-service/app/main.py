import logging

from fastapi import FastAPI

from app.config import settings
from app.routes.chat import router as chat_router
from app.routes.chat_sdk import router as chat_sdk_router

logging.basicConfig(
    level=settings.log_level,
    format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
    datefmt="%H:%M:%S",
)

app = FastAPI(title="Tool Call Service (framework-free function-calling POC)")
app.include_router(chat_router)
app.include_router(chat_sdk_router)


@app.get("/health")
async def health() -> dict:
    return {"status": "ok"}
