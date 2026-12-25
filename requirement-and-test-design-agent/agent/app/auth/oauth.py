"""Google OAuth2 login: redirect/callback routes, session-based auth, and a
FastAPI dependency for requiring a logged-in user on protected routes.
"""
from __future__ import annotations

from typing import Optional

from authlib.integrations.starlette_client import OAuth
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session

from app.auth.org_resolution import resolve_or_create_user
from app.config import settings
from app.db.database import get_session
from app.db.models import User
router = APIRouter()

_oauth = OAuth()
_oauth.register(
    name="google",
    server_metadata_url="https://accounts.google.com/.well-known/openid-configuration",
    client_kwargs={"scope": "openid email profile"},
)


def _google_client():
    if not settings.google_oauth_configured:
        raise HTTPException(500, "Google OAuth is not configured. Set GOOGLE_CLIENT_ID/SECRET and SESSION_SECRET_KEY.")
    client = _oauth.create_client("google")
    client.client_id = settings.google_client_id
    client.client_secret = settings.google_client_secret
    return client


@router.get("/auth/google/login")
async def google_login(request: Request):
    client = _google_client()
    return await client.authorize_redirect(request, settings.google_redirect_uri)


@router.get("/auth/google/callback")
async def google_callback(request: Request, session: Session = Depends(get_session)):
    client = _google_client()
    token = await client.authorize_access_token(request)
    userinfo = token.get("userinfo") or await client.userinfo(token=token)

    email = userinfo["email"]
    name = userinfo.get("name", email)
    google_sub = userinfo["sub"]

    user = resolve_or_create_user(session, email=email, name=name, google_sub=google_sub)
    session.flush()
    request.session["user_id"] = user.id
    return RedirectResponse(url="/")


@router.get("/auth/logout")
async def logout(request: Request):
    request.session.clear()
    return RedirectResponse(url="/")


@router.get("/auth/status")
def auth_status(request: Request, session: Session = Depends(get_session)):
    """Always-200 status check the frontend uses to tell apart 'OAuth isn't set up
    at all' (app stays usable without login) from 'OAuth is set up but this browser
    isn't logged in yet' (show a sign-in gate)."""
    if not settings.google_oauth_configured:
        return {"oauth_configured": False, "logged_in": False}
    user_id = request.session.get("user_id")
    user = session.get(User, user_id) if user_id else None
    if user is None:
        return {"oauth_configured": True, "logged_in": False}
    return {
        "oauth_configured": True,
        "logged_in": True,
        "email": user.email,
        "name": user.name,
        "role": user.role,
        "org_name": user.organization.name,
    }


@router.get("/auth/me")
def get_me(request: Request, session: Session = Depends(get_session)):
    user_id = request.session.get("user_id")
    if not user_id:
        raise HTTPException(401, "Not logged in.")
    user = session.get(User, user_id)
    if user is None:
        raise HTTPException(401, "Not logged in.")
    return {
        "id": user.id,
        "email": user.email,
        "name": user.name,
        "role": user.role,
        "org_id": user.org_id,
        "org_name": user.organization.name,
    }


def get_current_user(request: Request, session: Session = Depends(get_session)) -> User:
    """FastAPI dependency: use on any route that requires a logged-in user."""
    user_id = request.session.get("user_id")
    if not user_id:
        raise HTTPException(401, "Login required.")
    user = session.get(User, user_id)
    if user is None:
        raise HTTPException(401, "Login required.")
    return user


def get_current_user_optional(request: Request, session: Session = Depends(get_session)) -> Optional[User]:
    """Like get_current_user, but returns None instead of raising — used on routes
    that support both single-tenant mode (no Google OAuth configured) and
    multi-tenant mode (OAuth configured, login required), letting the route itself
    decide whether to enforce login based on `settings.google_oauth_configured`."""
    if not settings.google_oauth_configured:
        return None
    try:
        user_id = request.session.get("user_id")
    except AssertionError:
        # SessionMiddleware isn't installed (shouldn't happen when google_oauth_configured
        # is True, since that also requires session_secret_key, but guard defensively).
        return None
    if not user_id:
        return None
    return session.get(User, user_id)


def get_current_org_id(request: Request, session: Session = Depends(get_session)) -> Optional[int]:
    """Resolves the calling org via EITHER a logged-in browser session OR an
    `Authorization: Bearer <api_key>` header. The latter is how any external caller
    authenticates without a cookie-based session — a future Jira Forge app's thin
    backend, a CI script, etc. Returns None if neither is present/valid; routes using
    this decide what "no org" means for them (401, or single-tenant fallback)."""
    auth_header = request.headers.get("Authorization", "")
    if auth_header.startswith("Bearer "):
        from app.db import repository as db_repo  # local import: avoids a import-time cycle

        raw_key = auth_header.removeprefix("Bearer ").strip()
        api_key = db_repo.verify_api_key(session, raw_key)
        return api_key.org_id if api_key else None
    user = get_current_user_optional(request, session)
    return user.org_id if user else None
