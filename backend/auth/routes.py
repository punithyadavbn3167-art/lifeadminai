"""Authentication endpoints: register, login, logout, and current user."""

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from pydantic import BaseModel, Field

from auth.config import (
    ALLOW_USER_REGISTRATION,
    SESSION_COOKIE_NAME,
    SESSION_COOKIE_SAMESITE,
    SESSION_COOKIE_SECURE,
    SESSION_TTL_SECONDS,
)
from auth.dependencies import extract_session_token, get_current_user
from auth.store import (
    authenticate_user,
    create_session,
    register_user,
    revoke_session_token,
    update_user_display_name,
)


router = APIRouter(prefix="/auth", tags=["Authentication"])


class RegisterRequest(BaseModel):
    username: str = Field(min_length=3, max_length=40)
    password: str = Field(min_length=8, max_length=256)
    display_name: str | None = Field(default=None, max_length=80)


class LoginRequest(BaseModel):
    username: str = Field(min_length=1)
    password: str = Field(min_length=1)


class UpdateProfileRequest(BaseModel):
    display_name: str = Field(min_length=1, max_length=80)


def _set_session_cookie(response: Response, token: str) -> None:
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        httponly=True,
        secure=SESSION_COOKIE_SECURE,
        samesite=SESSION_COOKIE_SAMESITE,
        max_age=SESSION_TTL_SECONDS,
        path="/",
    )


@router.post("/register")
def register_endpoint(request: RegisterRequest, response: Response):
    if not ALLOW_USER_REGISTRATION:
        raise HTTPException(
            status_code=403,
            detail="Self-service registration is disabled. Contact an administrator.",
        )
    try:
        user = register_user(
            username=request.username,
            password=request.password,
            display_name=request.display_name,
        )
    except FileExistsError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    session = create_session(user["user_id"])
    _set_session_cookie(response, session["access_token"])
    return {
        "status": "AUTHENTICATED",
        "user": user,
        "access_token": session["access_token"],
        "expires_at": session["expires_at"],
    }


@router.post("/login")
def login_endpoint(request: LoginRequest, response: Response):
    user = authenticate_user(username=request.username, password=request.password)
    if not user:
        raise HTTPException(
            status_code=401,
            detail="Invalid username or password.",
        )
    session = create_session(user["user_id"])
    _set_session_cookie(response, session["access_token"])
    return {
        "status": "AUTHENTICATED",
        "user": user,
        "access_token": session["access_token"],
        "expires_at": session["expires_at"],
    }


@router.post("/logout")
def logout_endpoint(
    request: Request,
    response: Response,
    authorization: str | None = Header(default=None),
):
    token = extract_session_token(request=request, authorization=authorization)
    revoked = revoke_session_token(token)
    response.delete_cookie(key=SESSION_COOKIE_NAME, path="/")
    return {"status": "LOGGED_OUT", "revoked": revoked}


@router.get("/me")
def me_endpoint(current_user: dict = Depends(get_current_user)):
    return {"user": current_user}


@router.patch("/me")
def update_me_endpoint(
    request: UpdateProfileRequest,
    current_user: dict = Depends(get_current_user),
):
    try:
        user = update_user_display_name(
            user_id=current_user["user_id"],
            display_name=request.display_name,
        )
        return {"user": user}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
