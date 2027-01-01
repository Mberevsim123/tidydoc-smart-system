from typing import Annotated

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from .dependencies import Accounts, AppSettings, CurrentUser, Db, cookie_name
from .models import User
from .service import MIN_PASSWORD

router = APIRouter(prefix="/api/auth", tags=["accounts"])

Email = Annotated[str, Field(max_length=254, pattern=r"^\s*[^@\s]+@[^@\s]+\.[^@\s]+\s*$")]
NewPassword = Annotated[str, Field(min_length=MIN_PASSWORD, max_length=128)]
Password = Annotated[str, Field(min_length=1, max_length=128)]


class Registration(BaseModel):
    email: Email
    name: Annotated[str, Field(min_length=1, max_length=80, pattern=r"\S")]
    password: NewPassword


class Credentials(BaseModel):
    email: Email
    password: Password


class PasswordChange(BaseModel):
    current: Password
    new: NewPassword


class Confirmation(BaseModel):
    password: Password


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    email: str
    name: str
    role: str


def _sign_in(response: Response, accounts: Accounts, settings: AppSettings, user: User) -> None:
    response.set_cookie(
        cookie_name(settings), accounts.open_session(user), max_age=settings.session_days * 86400,
        httponly=True, secure=settings.production, samesite="lax", path="/",
    )  # fmt: skip


@router.post("/register", response_model=UserOut, status_code=201)
def register(data: Registration, request: Request, response: Response, accounts: Accounts,
             settings: AppSettings) -> User:  # fmt: skip
    request.app.state.limiter.hit(f"register:{request.client.host}", 10, 3600)
    user = accounts.register(data.email, data.name, data.password)
    _sign_in(response, accounts, settings, user)
    return user


@router.post("/login", response_model=UserOut)
def login(data: Credentials, request: Request, response: Response, accounts: Accounts,
          settings: AppSettings) -> User:  # fmt: skip
    limiter, address = request.app.state.limiter, request.client.host
    per_account = f"login:{address}:{data.email.strip().lower()}"
    limiter.hit(f"login:{address}", 50, 900)
    limiter.hit(per_account, 6, 900)
    user = accounts.authenticate(data.email, data.password)
    limiter.reset(per_account)
    _sign_in(response, accounts, settings, user)
    return user


@router.post("/logout", status_code=204)
def logout(request: Request, response: Response, accounts: Accounts, settings: AppSettings) -> None:
    accounts.close_session(request.cookies.get(cookie_name(settings)))
    response.delete_cookie(cookie_name(settings), path="/", secure=settings.production, httponly=True)


@router.get("/me", response_model=UserOut)
def me(user: CurrentUser) -> User:
    return user


@router.post("/password", status_code=204)
def change_password(data: PasswordChange, request: Request, response: Response, user: CurrentUser,
                    accounts: Accounts, settings: AppSettings) -> None:  # fmt: skip
    request.app.state.limiter.hit(f"password:{user.id}", 6, 900)
    accounts.change_password(user, data.current, data.new)
    _sign_in(response, accounts, settings, user)


@router.post("/delete", status_code=204)
def delete_account(data: Confirmation, request: Request, response: Response, user: CurrentUser,
                   accounts: Accounts, db: Db, settings: AppSettings) -> None:  # fmt: skip
    """Removes the account, its documents and its files for good."""
    request.app.state.limiter.hit(f"password:{user.id}", 6, 900)
    accounts.confirm_password(user, data.password)
    request.app.state.documents.delete_all_for(db, user.id)
    db.delete(user)
    db.commit()
    response.delete_cookie(cookie_name(settings), path="/", secure=settings.production, httponly=True)
