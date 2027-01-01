"""Authentication (who are you?) and authorization (may you do this?) for the routes."""

from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy.orm import Session

from ..core.config import Settings
from ..core.database import get_session
from ..core.errors import NotAllowed
from .models import User, UserRole
from .service import AccountService

Db = Annotated[Session, Depends(get_session)]


def settings_of(request: Request) -> Settings:
    return request.app.state.settings


AppSettings = Annotated[Settings, Depends(settings_of)]


def cookie_name(settings: Settings) -> str:
    # The __Host- prefix makes browsers refuse the cookie unless it is secure and host-only.
    return "__Host-tidydoc" if settings.production else "tidydoc"


def account_service(db: Db, settings: AppSettings) -> AccountService:
    return AccountService(db, settings.session_days)


Accounts = Annotated[AccountService, Depends(account_service)]


def current_user(request: Request, accounts: Accounts, settings: AppSettings) -> User:
    return accounts.user_for(request.cookies.get(cookie_name(settings)))


CurrentUser = Annotated[User, Depends(current_user)]


def admin_user(user: CurrentUser) -> User:
    if user.role != UserRole.ADMIN:
        raise NotAllowed("Only administrators can do this.")
    return user


AdminUser = Annotated[User, Depends(admin_user)]
