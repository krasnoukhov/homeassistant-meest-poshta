"""Fixtures for Meest tests."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from pytest_homeassistant.test_util.aiohttp import (
    AiohttpClientMocker,
    AiohttpClientMockResponse,
)
from yarl import URL

from custom_components.meest_poshta.api import PARCELS_URL, REFRESH_URL

from . import SHIPMENTS, make_token


class FakeApi:
    """24.meest.com: rotates refresh tokens and pages `items`.

    A renewal revokes the refresh token it was given, as Meest does.
    """

    def __init__(self, mocker: AiohttpClientMocker) -> None:
        self._mocker = mocker
        self.items: list[dict[str, Any]] = list(SHIPMENTS)
        self.refresh_tokens: set[str] = set()
        self.access: str | None = None
        self.status = 200
        self.refresh_status = 200
        self.exc: BaseException | None = None
        # Turn down every access token, renewed or not
        self.reject_access = False
        self.renewals = 0
        self.requests: list[URL] = []

    def new_session(self) -> str:
        """A refresh token as if signed in in a browser."""
        token = make_token()
        self.refresh_tokens.add(token)
        return token

    def _headers(self) -> dict[str, str]:
        return self._mocker.mock_calls[-1][3] or {}

    async def refresh(self, method: str, url: URL, data: Any):
        self.requests.append(url)
        if self.exc is not None:
            raise self.exc
        if self.refresh_status != 200:
            return AiohttpClientMockResponse(method, url, status=self.refresh_status)
        cookie = self._headers().get("Cookie", "")
        token = cookie.removeprefix("refresh_token=")
        if token not in self.refresh_tokens:
            body = {"status": "failure", "result": {"error": {"code": 403}}}
            return AiohttpClientMockResponse(method, url, status=403, json=body)
        self.refresh_tokens.discard(token)
        new = self.new_session()
        # Access tokens live a day
        self.access = make_token(expires_in=timedelta(days=1))
        self.renewals += 1
        return AiohttpClientMockResponse(
            method,
            url,
            json={"status": "success", "result": {"access": self.access}},
            cookies={"refresh_token": new},
        )

    async def parcels(self, method: str, url: URL, data: Any):
        self.requests.append(url)
        if self.exc is not None:
            raise self.exc
        auth = self._headers().get("Authorization", "")
        if self.reject_access or auth != f"Bearer {self.access}":
            return AiohttpClientMockResponse(method, url, status=401, json={})
        if self.status != 200:
            return AiohttpClientMockResponse(
                method, url, status=self.status, text="<html>error</html>"
            )
        assert url.query["to_me"] == "1"
        page, size = int(url.query["page"]), int(url.query["resultsPerPage"])
        batch = self.items[(page - 1) * size : page * size]
        return AiohttpClientMockResponse(
            method, url, json={"status": "success", "result": {"list": batch}}
        )


@pytest.fixture
def api(aioclient_mock: AiohttpClientMocker) -> FakeApi:
    """Answer the integration's session (aioclient_mock replaces it)."""
    fake = FakeApi(aioclient_mock)
    aioclient_mock.post(REFRESH_URL, side_effect=fake.refresh)
    aioclient_mock.get(PARCELS_URL, side_effect=fake.parcels)
    return fake
