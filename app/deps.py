from fastapi import HTTPException, Request

from .security import COOKIE_NAME, read_session


def current_user(request: Request) -> str:
    user = read_session(request.cookies.get(COOKIE_NAME))
    if not user:
        raise HTTPException(status_code=401, detail="未登录")
    return user
