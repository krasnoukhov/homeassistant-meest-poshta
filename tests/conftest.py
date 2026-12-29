"""Fixtures for Meest tests."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from aiohttp import ClientSession
import pytest
from pytest_homeassistant.test_util.aiohttp import (
    AiohttpClientMocker,
    AiohttpClientMockResponse,
)
from yarl import URL

from homeassistant.core import HomeAssistant

from custom_components.meest_poshta.api import (
    DETAILS_EXT_URL,
    DETAILS_URL,
    PARCELS_URL,
    REFRESH_URL,
    STORAGE_URL,
)

from . import SHIPMENTS, make_token


class FakeApi:
    """24.meest.com: rotates refresh tokens, pages `items` and `to_send`.

    A renewal revokes the refresh token it was given, as Meest does. A
    parcel's page has its `planned` delivery date and, at a branch, the
    `storage` end, both by shipment ID.
    """

    def __init__(self, mocker: AiohttpClientMocker) -> None:
        self._mocker = mocker
        self.items: list[dict[str, Any]] = list(SHIPMENTS)
        self.to_send: list[dict[str, Any]] = []
        self.planned: dict[str, str] = {}
        self.storage: dict[str, str] = {}
        self.details_status = 200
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

    def _refused(self, method: str, url: URL) -> AiohttpClientMockResponse | None:
        self.requests.append(url)
        if self.exc is not None:
            raise self.exc
        auth = self._headers().get("Authorization", "")
        if self.reject_access or auth != f"Bearer {self.access}":
            return AiohttpClientMockResponse(method, url, status=401, json={})
        return None

    async def parcels(self, method: str, url: URL, data: Any):
        if refused := self._refused(method, url):
            return refused
        if self.status != 200:
            return AiohttpClientMockResponse(
                method, url, status=self.status, text="<html>error</html>"
            )
        if url.query.get("from_me") == "1":
            assert url.query["status"] == "2"
            items = self.to_send
        else:
            assert url.query["to_me"] == "1"
            items = self.items
        page, size = int(url.query["page"]), int(url.query["resultsPerPage"])
        batch = items[(page - 1) * size : page * size]
        return AiohttpClientMockResponse(
            method, url, json={"status": "success", "result": {"list": batch}}
        )

    async def details(self, method: str, url: URL, data: Any):
        if refused := self._refused(method, url):
            return refused
        if self.details_status != 200:
            return AiohttpClientMockResponse(method, url, status=self.details_status)
        assert set(data) == {"id", "type"}
        result = {"delivery_date": self.planned.get(data["id"], ""), "status": 3}
        return AiohttpClientMockResponse(
            method, url, json={"status": "success", "result": result}
        )

    async def storage_date(self, method: str, url: URL, data: Any):
        if refused := self._refused(method, url):
            return refused
        if data["parcelID"] not in self.storage:
            error = {"code": "400", "message": "Storage can be extended only after…"}
            body = {"status": "failure", "result": {"error": error}}
            return AiohttpClientMockResponse(method, url, status=400, json=body)
        result = {
            "dateNow": self.storage[data["parcelID"]],
            "dateNew": "2026-12-31",
            "cost": 30,
            "remainingDaysOfExtension": 7,
        }
        return AiohttpClientMockResponse(
            method, url, json={"status": "success", "result": result}
        )


@pytest.fixture
def api(
    aioclient_mock: AiohttpClientMocker, monkeypatch: pytest.MonkeyPatch
) -> FakeApi:
    """Answer the integration's sessions.

    aioclient_mock's own never close; these do when Home Assistant's would, and
    then refuse requests.
    """

    def create_session(
        hass: HomeAssistant, *args: Any, auto_cleanup_method: Any = None, **kwargs: Any
    ) -> ClientSession:
        session = aioclient_mock.create_session(hass.loop)

        async def request(*args: Any, **kwargs: Any) -> AiohttpClientMockResponse:
            if session.closed:
                raise RuntimeError("Session is closed")
            return await aioclient_mock.match_request(*args, **kwargs)

        object.__setattr__(session, "_request", request)
        if auto_cleanup_method is not None:
            auto_cleanup_method(hass, session)
        return session

    monkeypatch.setattr(
        "homeassistant.helpers.aiohttp_client._async_create_clientsession",
        create_session,
    )
    fake = FakeApi(aioclient_mock)
    aioclient_mock.post(REFRESH_URL, side_effect=fake.refresh)
    aioclient_mock.get(PARCELS_URL, side_effect=fake.parcels)
    aioclient_mock.post(DETAILS_URL, side_effect=fake.details)
    aioclient_mock.post(DETAILS_EXT_URL, side_effect=fake.details)
    aioclient_mock.post(STORAGE_URL, side_effect=fake.storage_date)
    return fake
