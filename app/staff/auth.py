import os
import secrets
from typing import Annotated

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from app.staff.presentation import render

router = APIRouter(prefix="/staff")


def require_staff(request: Request) -> None:
    if not request.session.get("staff"):
        raise HTTPException(status_code=303, headers={"Location": "/staff/login"})


def csrf_token(request: Request) -> str:
    if "csrf" not in request.session:
        request.session["csrf"] = secrets.token_urlsafe(24)
    return request.session["csrf"]


async def require_csrf(request: Request) -> None:
    csrf = (await request.form()).get("csrf")
    expected = request.session.get("csrf")
    if not expected or not isinstance(csrf, str) or not secrets.compare_digest(expected.encode(), csrf.encode()):
        raise HTTPException(403, "페이지가 만료됐어요. 새로고침하고 다시 시도해 주세요.")


def redirect(path: str) -> RedirectResponse:
    return RedirectResponse(path, status_code=303)


@router.get("", include_in_schema=False)
@router.get("/", include_in_schema=False)
def staff_home():
    return redirect("/staff/tickets")


@router.get("/login", include_in_schema=False)
def login_page(request: Request):
    if request.session.get("staff"):
        return redirect("/staff/tickets")
    return render(request, "login.html", csrf=csrf_token(request))


@router.post("/login", dependencies=[Depends(require_csrf)], include_in_schema=False)
def login(request: Request, password: Annotated[str, Form()]):
    configured = os.getenv("STAFF_PASSWORD")
    if not configured:
        return render(
            request, "login.html", csrf=csrf_token(request), status=503,
            error="담당자 비밀번호 설정이 필요합니다.",
        )
    if not secrets.compare_digest(configured.encode(), password.encode()):
        return render(
            request, "login.html", csrf=csrf_token(request), status=401,
            error="비밀번호를 확인해 주세요.",
        )
    request.session.clear()
    request.session["staff"] = True
    return redirect("/staff/tickets")


@router.post("/logout", dependencies=[Depends(require_staff), Depends(require_csrf)], include_in_schema=False)
def logout(request: Request):
    request.session.clear()
    return redirect("/staff/login")
