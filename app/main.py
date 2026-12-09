import os
import secrets

from fastapi import FastAPI, HTTPException
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from starlette.middleware.sessions import SessionMiddleware

from app import home
from app.db.session import get_engine
from app.staff import auth, extensions, notices, tickets
from app.staff.presentation import STAFF_DIRECTORY
from app.voice import browser
from app.web_ui import APP_DIRECTORY

app = FastAPI(title="한통")
app.add_middleware(
    SessionMiddleware,
    secret_key=secrets.token_urlsafe(32),
    session_cookie="hantong_staff",
    same_site="strict",
    https_only=os.getenv("STAFF_COOKIE_SECURE") == "1",
    max_age=8 * 60 * 60,
    path="/staff",
)
app.mount("/static", StaticFiles(directory=APP_DIRECTORY / "static"), name="shared_static")
app.mount("/staff/static", StaticFiles(directory=STAFF_DIRECTORY / "static"), name="staff_static")
app.include_router(auth.router)
app.include_router(tickets.router)
app.include_router(notices.router)
app.include_router(extensions.router)
app.mount("/call/static", StaticFiles(directory=browser.DIRECTORY / "static"), name="call_static")
app.include_router(browser.router)
app.include_router(home.router)


@app.get("/favicon.ico", include_in_schema=False)
def favicon() -> RedirectResponse:
    return RedirectResponse("/static/brand/favicon-32.png")


@app.get("/health")
def health() -> dict[str, str]:
    try:
        with get_engine().connect() as connection:
            connection.execute(text("SELECT 1"))
    except (KeyError, SQLAlchemyError) as exc:
        raise HTTPException(status_code=503, detail="Database unavailable") from exc
    return {"status": "ok"}
