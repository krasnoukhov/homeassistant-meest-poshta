"""Tests for turning Meest shipments into parcels."""

from __future__ import annotations

from datetime import datetime

import pytest

from custom_components.meest_poshta.parcels import (
    TZ,
    Branch,
    Parcel,
    parse_parcel,
    parse_parcels,
    ready_by_branch,
)

from . import ABROAD, IN_TRANSIT, READY, RECEIVED, SHIPMENTS, shipment


def test_fixture() -> None:
    parcels = parse_parcels(SHIPMENTS)
    assert [(p.number, p.category, p.status_name) for p in parcels] == [
        ("MEEST0000001", "in_transit", "В дорозі"),
        ("MEEST0000002", "ready", "Готове до видачі"),
        ("CR000000003PL", "in_transit", "Прибуло в Україну"),
        ("CR000000004CZ", "received", "Отримано"),
    ]
    assert [p.number for p in parcels if p.in_transit] == [
        "MEEST0000001",
        "CR000000003PL",
    ]
    assert [p.number for p in parcels if p.ready] == ["MEEST0000002"]


def test_branch() -> None:
    parcel = parse_parcel(READY)
    assert parcel.branch == Branch(
        id="7@Київ",
        number="7",
        place="Київ",
        address="вул. Хрещатик, 22",
        kind="Поштове",
    )
    assert parcel.branch.title == "Kyiv 7"
    assert list(ready_by_branch([parcel])) == ["7@Київ"]


@pytest.mark.parametrize(
    ("address", "place", "number", "rest"),
    [
        (
            "Партнерське №119 м.Крихівці, вул. Слобідська, 2",
            "Крихівці",
            "119",
            "вул. Слобідська, 2",
        ),
        (
            "Вантажне №1 м.Івано-Франківськ, вул. Ботанічна, 6",
            "Івано-Франківськ",
            "1",
            "вул. Ботанічна, 6",
        ),
        (
            "Поштомат №3001 смт Богородчани, вул. Шевченка, 1",
            "Богородчани",
            "3001",
            "вул. Шевченка, 1",
        ),
        ("№5 с.Микитинці", "Микитинці", "5", None),
    ],
)
def test_branch_addresses(
    address: str, place: str, number: str, rest: str | None
) -> None:
    branch = parse_parcel(shipment(destination_address=address)).branch
    assert (branch.place, branch.number, branch.address) == (place, number, rest)


def test_international_branch_by_place() -> None:
    """International parcels name a placeholder branch: "№0 м.Львів, …"."""
    branch = parse_parcel(shipment(ABROAD, status=4)).branch
    assert branch == Branch(id="Одеса", number=None, place="Одеса")
    assert branch.title == "Odesa"

    unknown = parse_parcel(shipment(ABROAD, status=4, recipientNP="")).branch
    assert unknown.id == "unknown"


def test_international_statuses() -> None:
    """International codes differ; the domestic ones fill in the rest."""

    def status(code: int) -> tuple[str, str]:
        parcel = parse_parcel(shipment(ABROAD, status=code))
        return parcel.status_name, parcel.category

    assert status(11) == ("В дорозі Україною", "in_transit")
    assert status(13) == ("Відправлено з України", "in_transit")
    assert status(8) == ("Повернення", "returned")
    assert status(4) == ("Готове до видачі", "ready")
    assert status(99) == ("Невідомо", "other")


def test_courier() -> None:
    """Ready for the courier is still on its way, and has no branch."""
    parcel = parse_parcel(shipment(recipientAddressType="address"))
    assert parcel.status_name == "Готове до доставки"
    assert parcel.branch is None
    assert not parcel.ready
    assert parcel.in_transit


def test_details() -> None:
    details = parse_parcel(READY).details
    assert details == {
        "number": "MEEST0000002",
        "order_number": None,
        "status": "Готове до видачі",
        "status_code": "4",
        "category": "ready",
        "created": "2026-12-09T12:00:00+02:00",
        "sent": "2026-12-09T18:00:00+02:00",
        "received": None,
        "sender": "Shop",
        "from": "Львів",
        "to": "Kyiv 7",
        "address": "вул. Хрещатик, 22",
        "international": False,
        "declared_value": 0.0,
        # Cash on delivery plus the delivery, the recipient's to pay
        "to_pay": 320.0,
    }
    abroad = parse_parcel(ABROAD).details
    assert abroad["sender"] == "Shop EU"
    assert abroad["order_number"] == "ORDER0000003"
    assert abroad["to"] == "Odesa"
    assert abroad["international"] is True


def test_dates_in_kyiv_time() -> None:
    parcel = parse_parcel(RECEIVED)
    assert parcel.received == datetime(2026, 12, 1, 15, 45, 10, tzinfo=TZ)


def test_round_trip() -> None:
    for parcel in parse_parcels(SHIPMENTS):
        assert Parcel.from_dict(parcel.as_dict()) == parcel


@pytest.mark.parametrize(
    "item",
    [None, [], {}, shipment(id=None), shipment(barcode="", parcel_number="")],
)
def test_not_a_parcel(item) -> None:
    assert parse_parcel(item) is None


def test_repeats_dropped() -> None:
    assert len(parse_parcels([IN_TRANSIT, IN_TRANSIT, READY])) == 2


def test_same_id_other_type() -> None:
    """Domestic and international IDs are separate sequences."""
    parcels = parse_parcels([READY, shipment(ABROAD, id=READY["id"])])
    assert len(parcels) == 2
