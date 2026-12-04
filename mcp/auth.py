import hmac
import os

from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware


MCP_API_KEY = os.getenv("MCP_API_KEY")
if not MCP_API_KEY:
    raise RuntimeError("MCP_API_KEY environment variable must be set")


class APIKeyMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        if request.url.path.startswith("/mcp"):
            api_key = request.headers.get("X-API-Key")
            if not api_key or not hmac.compare_digest(api_key, MCP_API_KEY):
                return JSONResponse(
                    status_code=403,
                    content={"detail": "Invalid API key"}
                )
        return await call_next(request)