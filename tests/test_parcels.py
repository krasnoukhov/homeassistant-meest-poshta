"""Tests for turning Meest shipments into parcels."""

from __future__ import annotations

from datetime import datetime

import pytest

from custom_components.meest_poshta.parcels import (
    SENT,
    TZ,
    Branch,
    Parcel,
    incoming_branches,
    parse_date,
    parse_parcel,
    parse_parcels,
    ready_by_branch,
)

from . import ABROAD, IN_TRANSIT, READY, RECEIVED, SHIPMENTS, TO_SEND, shipment


def test_fixture() -> None:
    parcels = parse_parcels(SHIPMENTS)
    assert [(p.number, p.category, p.status()) for p in parcels] == [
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
        return parcel.status(), parcel.category

    assert status(11) == ("В дорозі Україною", "in_transit")
    assert status(13) == ("Відправлено з України", "in_transit")
    assert status(8) == ("Повернення", "returned")
    assert status(4) == ("Готове до видачі", "ready")
    assert status(99) == ("Невідомо", "other")


def test_courier() -> None:
    """Ready for the courier is still on its way, and has no branch."""
    parcel = parse_parcel(shipment(recipientAddressType="address"))
    assert parcel.status() == "Готове до доставки"
    assert parcel.status(english=True) == "Ready for delivery"
    assert parcel.branch is None
    assert not parcel.ready
    assert parcel.in_transit


def test_details() -> None:
    details = parse_parcel(READY).details()
    assert details == {
        "number": "MEEST0000002",
        "order_number": None,
        "status": "Готове до видачі",
        "status_code": "4",
        "category": "ready",
        "description": "Книги",
        "created": "2026-12-09T12:00:00+02:00",
        "sent": "2026-12-09T18:00:00+02:00",
        "expected": None,
        "received": None,
        "returns_on": None,
        "sender": "Shop",
        "recipient": "Тест Одержувач",
        "from": "Львів",
        "to": "Kyiv 7",
        "address": "вул. Хрещатик, 22",
        "international": False,
        "declared_value": 0.0,
        # Cash on delivery plus the delivery, the recipient's to pay
        "to_pay": 320.0,
    }
    abroad = parse_parcel(ABROAD).details()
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


def test_details_in_english() -> None:
    """Statuses and where from in English; the rest as Meest has it."""
    details = parse_parcel(READY).details(english=True)
    assert details["status"] == "Ready for pickup"
    assert details["from"] == "Lviv"
    assert details["to"] == "Kyiv 7"
    assert details["address"] == "вул. Хрещатик, 22"
    assert parse_parcel(ABROAD).details(english=True)["status"] == "Arrived in Ukraine"


def test_to_send() -> None:
    parcel = parse_parcel(TO_SEND, SENT)
    assert parcel.to_send
    assert not parcel.in_transit
    assert parcel.key == "sent:internal:1000005"
    assert (parcel.kind, parcel.shipment_id) == ("internal", "1000005")
    details = parcel.details()
    assert details["status"] == "Створено"
    assert details["recipient"] == "Друг"
    assert details["to"] == "Trostianets 5"
    # Its destination isn't a branch parcels come to
    assert incoming_branches([parcel]) == {}


def test_sent_and_incoming_kept_apart() -> None:
    """A parcel to yourself is in both lists."""
    incoming = parse_parcel(shipment(TO_SEND, status=3))
    assert incoming.key != parse_parcel(TO_SEND, SENT).key


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("2026-12-23T00:00:00", datetime(2026, 12, 23, tzinfo=TZ)),
        ("2026-12-23 18:00:00", datetime(2026, 12, 23, 18, tzinfo=TZ)),
        ("2026-12-23", datetime(2026, 12, 23, tzinfo=TZ)),
        ("23.12.2026", datetime(2026, 12, 23, tzinfo=TZ)),
        ("", None),
        (None, None),
        ("soon", None),
    ],
)
def test_parse_date(value, expected) -> None:
    assert parse_date(value) == expected


def test_dates_round_trip() -> None:
    parcel = parse_parcel(IN_TRANSIT).with_dates(
        datetime(2026, 12, 23, tzinfo=TZ), datetime(2026, 12, 30, tzinfo=TZ)
    )
    assert parcel.details()["expected"] == "2026-12-23T00:00:00+02:00"
    assert Parcel.from_dict(parcel.as_dict()) == parcel


def test_restores_older_snapshot() -> None:
    """0.1 stored the status name and none of the new fields."""
    data = parse_parcel(READY).as_dict()
    for key in ("description", "recipient", "expected", "returns_on", "direction"):
        del data[key]
    data["status_name"] = "Готове до видачі"
    parcel = Parcel.from_dict(data)
    assert parcel.ready
    assert parcel.status() == "Готове до видачі"
