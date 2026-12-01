import hmac
import os
import json
from pathlib import Path

from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import JSONResponse
from starlette.middleware.trustedhost import TrustedHostMiddleware

ROOT = Path(__file__).resolve().parents[1]
PROFILE = ROOT / ".private" / "profile.json"
PRIVATE_PROFILE = ROOT / ".private" / "application-profile.json"
app = FastAPI(title="Diksha Jena Profile API", version="1.0.0")
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])


def read_json(path: Path) -> dict:
    if not path.is_file():
        raise HTTPException(status_code=503, detail=f"Missing local profile file: {path.name}")
    return json.loads(path.read_text(encoding="utf-8"))


@app.get("/api/v1/profile")
def get_profile():
    return read_json(PROFILE)


@app.get("/api/v1/profile/{category}")
def get_category(category: str):
    profile = read_json(PROFILE)
    if category not in profile or category == "schemaVersion":
        raise HTTPException(status_code=404, detail="Unknown profile category")
    return profile[category]


@app.get("/api/v1/application-profile")
def get_application_profile(authorization: str = Header(default="")):
    token = os.environ.get("PROFILE_API_TOKEN")
    if not token or not hmac.compare_digest(authorization.encode(), f"Bearer {token}".encode()):
        raise HTTPException(status_code=401, detail="Valid bearer token required")
    if not PRIVATE_PROFILE.is_file():
        raise HTTPException(status_code=503, detail="Local application profile is missing")
    return JSONResponse(
        {
            "profile": read_json(PROFILE),
            **read_json(PRIVATE_PROFILE),
        },
        headers={"Cache-Control": "no-store"},
    )
