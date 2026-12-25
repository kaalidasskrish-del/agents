"""Authentication handlers for the API Testing Agent (API key, Bearer, Basic, OAuth 2.0)."""

from __future__ import annotations

import base64
import time
from typing import Protocol

import httpx

from api_agent.models import AuthConfig


class AuthHandlerError(RuntimeError):
    """Raised when credentials cannot be applied or an OAuth token cannot be fetched."""


class AuthHandler(Protocol):
    async def apply(
        self,
        client: httpx.AsyncClient,
        headers: dict[str, str],
        query_params: dict[str, object],
        *,
        force_refresh: bool = False,
    ) -> None: ...


class NoAuthHandler:
    async def apply(
        self,
        client: httpx.AsyncClient,
        headers: dict[str, str],
        query_params: dict[str, object],
        *,
        force_refresh: bool = False,
    ) -> None:
        return None


class ApiKeyAuthHandler:
    def __init__(self, config: AuthConfig) -> None:
        if not config.api_key:
            raise AuthHandlerError("auth_type='api_key' requires 'api_key'.")
        self._key = config.api_key
        self._name = config.api_key_name
        self._location = config.api_key_in

    async def apply(
        self,
        client: httpx.AsyncClient,
        headers: dict[str, str],
        query_params: dict[str, object],
        *,
        force_refresh: bool = False,
    ) -> None:
        if self._location == "header":
            headers[self._name] = self._key
        elif self._location == "query":
            query_params[self._name] = self._key
        else:
            existing = headers.get("Cookie", "")
            pair = f"{self._name}={self._key}"
            headers["Cookie"] = f"{existing}; {pair}" if existing else pair


class BearerAuthHandler:
    def __init__(self, config: AuthConfig) -> None:
        if not config.bearer_token:
            raise AuthHandlerError("auth_type='bearer' requires 'bearer_token'.")
        self._token = config.bearer_token

    async def apply(
        self,
        client: httpx.AsyncClient,
        headers: dict[str, str],
        query_params: dict[str, object],
        *,
        force_refresh: bool = False,
    ) -> None:
        headers["Authorization"] = f"Bearer {self._token}"


class BasicAuthHandler:
    def __init__(self, config: AuthConfig) -> None:
        if config.username is None or config.password is None:
            raise AuthHandlerError("auth_type='basic' requires 'username' and 'password'.")
        raw = f"{config.username}:{config.password}".encode()
        self._encoded = base64.b64encode(raw).decode("ascii")

    async def apply(
        self,
        client: httpx.AsyncClient,
        headers: dict[str, str],
        query_params: dict[str, object],
        *,
        force_refresh: bool = False,
    ) -> None:
        headers["Authorization"] = f"Basic {self._encoded}"


class OAuth2ClientCredentialsHandler:
    """Fetches, caches, and refreshes OAuth 2.0 access tokens using client credentials."""

    def __init__(self, config: AuthConfig) -> None:
        if not (config.token_url and config.client_id and config.client_secret):
            raise AuthHandlerError(
                "auth_type='oauth2_client_credentials' requires "
                "'token_url', 'client_id', and 'client_secret'."
            )
        self._token_url = config.token_url
        self._client_id = config.client_id
        self._client_secret = config.client_secret
        self._scope = config.scope
        self._audience = config.audience
        self._extra = dict(config.extra_token_params)
        self._access_token: str | None = None
        self._expires_at: float = 0.0

    async def _fetch_token(self, client: httpx.AsyncClient) -> str:
        form: dict[str, str] = {
            "grant_type": "client_credentials",
            "client_id": self._client_id,
            "client_secret": self._client_secret,
        }
        if self._scope:
            form["scope"] = self._scope
        if self._audience:
            form["audience"] = self._audience
        form.update(self._extra)

        response = await client.post(self._token_url, data=form)
        if response.status_code >= 400:
            raise AuthHandlerError(
                f"OAuth2 token request failed with status {response.status_code}."
            )
        payload = response.json()
        token = payload.get("access_token") if isinstance(payload, dict) else None
        if not isinstance(token, str) or not token:
            raise AuthHandlerError("OAuth2 token response missing 'access_token'.")
        expires_in = payload.get("expires_in", 3600)
        try:
            ttl = max(1, int(expires_in) - 30)
        except (TypeError, ValueError):
            ttl = 300
        self._access_token = token
        self._expires_at = time.monotonic() + ttl
        return token

    async def apply(
        self,
        client: httpx.AsyncClient,
        headers: dict[str, str],
        query_params: dict[str, object],
        *,
        force_refresh: bool = False,
    ) -> None:
        if force_refresh or not self._access_token or time.monotonic() >= self._expires_at:
            await self._fetch_token(client)
        headers["Authorization"] = f"Bearer {self._access_token}"


def build_auth_handler(config: AuthConfig) -> AuthHandler:
    """Instantiate the appropriate auth handler for `config.auth_type`."""
    if config.auth_type == "none":
        return NoAuthHandler()
    if config.auth_type == "api_key":
        return ApiKeyAuthHandler(config)
    if config.auth_type == "bearer":
        return BearerAuthHandler(config)
    if config.auth_type == "basic":
        return BasicAuthHandler(config)
    if config.auth_type == "oauth2_client_credentials":
        return OAuth2ClientCredentialsHandler(config)
    raise AuthHandlerError(f"Unsupported auth_type: {config.auth_type!r}")
