from fastapi import APIRouter, Depends, HTTPException, Response
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session

from ..config import settings
from ..db import get_db
from ..deps import current_user
from ..schemas import LoginIn
from ..security import COOKIE_NAME, make_session, verify_admin
from ..services import x_client

router = APIRouter()


@router.post("/api/login")
def login(payload: LoginIn, response: Response):
    if not verify_admin(payload.username, payload.password):
        raise HTTPException(status_code=401, detail="用户名或密码错误")
    response.set_cookie(
        COOKIE_NAME,
        make_session(payload.username),
        httponly=True,
        samesite="lax",
        max_age=settings.session_max_age,
        path="/",
    )
    return {"ok": True, "username": payload.username}


@router.post("/api/logout")
def logout(response: Response):
    response.delete_cookie(COOKIE_NAME, path="/")
    return {"ok": True}


@router.get("/api/me")
def me(user: str = Depends(current_user)):
    return {"username": user}


@router.get("/api/auth/x/login")
def x_login(db: Session = Depends(get_db), _: str = Depends(current_user)):
    try:
        return {"url": x_client.build_authorize_url(db)}
    except x_client.XError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/api/auth/x/callback")
def x_callback(state: str = "", code: str = "", error: str = "", db: Session = Depends(get_db)):
    if error or not code:
        return RedirectResponse(url="/admin/?x=error")
    try:
        x_client.exchange_code(db, state, code)
    except x_client.XError:
        return RedirectResponse(url="/admin/?x=error")
    return RedirectResponse(url="/admin/?x=connected")


@router.get("/api/auth/x/status")
def x_status(db: Session = Depends(get_db), _: str = Depends(current_user)):
    return x_client.status(db)


@router.post("/api/auth/x/disconnect")
def x_disconnect(db: Session = Depends(get_db), _: str = Depends(current_user)):
    x_client.disconnect(db)
    return {"ok": True}
