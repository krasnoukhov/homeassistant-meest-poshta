"""Turns Meest Office's shipments into parcels; nothing else reads the raw API."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime
import re
from typing import Any
from zoneinfo import ZoneInfo

from translitua import UkrainianKMU, translit

DATE_FORMAT = "%Y-%m-%d %H:%M:%S"
# Dates come without a zone. Handovers fall in branch hours in Kyiv time, and
# match the app's to the second.
TZ = ZoneInfo("Europe/Kyiv")

CREATED = "created"
IN_TRANSIT = "in_transit"
READY = "ready"
RECEIVED = "received"
RETURNED = "returned"
REFUSED = "refused"
OTHER = "other"

# Statuses as the site names them: (name, category). Domestic ("internal")
# parcels number them one way, international ("external") ones another.
DOMESTIC: dict[int, tuple[str, str]] = {
    1: ("Не створено", CREATED),
    2: ("Створено", CREATED),
    3: ("В дорозі", IN_TRANSIT),
    4: ("Готове до видачі", READY),
    5: ("В дорозі", IN_TRANSIT),
    6: ("Отримано", RECEIVED),
    7: ("Відмова", REFUSED),
    8: ("Повернено", RETURNED),
    9: ("В дорозі", IN_TRANSIT),
    10: ("Видалено", OTHER),
    11: ("В дорозі", IN_TRANSIT),
    12: ("Втрачено", OTHER),
    14: ("Повернено в Україну", RETURNED),
    15: ("Утилізовано", OTHER),
}
INTERNATIONAL: dict[int, tuple[str, str]] = {
    2: ("Створено", CREATED),
    6: ("Отримано", RECEIVED),
    7: ("Відмова", REFUSED),
    8: ("Повернення", RETURNED),
    11: ("В дорозі Україною", IN_TRANSIT),
    13: ("Відправлено з України", IN_TRANSIT),
    14: ("Прибуло в Україну", IN_TRANSIT),
}
# The site's map has no "ready" for international parcels; they're assumed to
# use the domestic codes for the rest, 4 included
COURIER_READY = "Готове до доставки"

# "Партнерське №119 м.Крихівці, вул. Слобідська, 2"; "№0 м.Львів, …" stands
# for an international parcel's branch not known yet
BRANCH = re.compile(
    r"^(?P<kind>[^№]*?)\s*№\s*(?P<number>\d+)\s+"
    r"(?:(?:смт|с-ще|м|с)(?:\.\s*|\s+))?(?P<place>[^,]+?)\s*(?:,\s*(?P<address>.+))?$"
)
UNKNOWN_BRANCH = "Unknown branch"


@dataclass(frozen=True)
class Branch:
    """Where a parcel goes: a branch, or only the place when that's all Meest says."""

    id: str
    number: str | None
    place: str
    address: str | None = None
    kind: str | None = None

    @property
    def title(self) -> str:
        """Place and number in Latin letters: "Krykhivtsi 119"."""
        name = f"{self.place} {self.number}" if self.number else self.place
        return translit(name, UkrainianKMU)


@dataclass(frozen=True)
class Parcel:
    """An incoming parcel, carrier independent."""

    id: str
    number: str
    status_code: str
    status_name: str
    category: str
    international: bool
    # recipientAddressType: "branch", or "address" for the courier
    delivery: str
    branch: Branch | None
    order_number: str | None = None
    created: datetime | None = None
    sent: datetime | None = None
    received: datetime | None = None
    sender: str | None = None
    origin: str | None = None
    declared_value: float | None = None
    to_pay: float | None = None

    @property
    def key(self) -> str:
        """Tells parcels apart, also in storage."""
        return self.id

    @property
    def ready(self) -> bool:
        """Waiting at its branch."""
        return self.category == READY and self.delivery == "branch"

    @property
    def in_transit(self) -> bool:
        """On its way, a courier's ready-to-deliver one too."""
        return self.category == IN_TRANSIT or (
            self.category == READY and self.delivery != "branch"
        )

    @property
    def details(self) -> dict[str, Any]:
        """What the sensors' details attribute and the status event show."""
        branch = self.branch
        return {
            "number": self.number,
            "order_number": self.order_number,
            "status": self.status_name,
            "status_code": self.status_code,
            "category": self.category,
            "created": _iso(self.created),
            "sent": _iso(self.sent),
            "received": _iso(self.received),
            "sender": self.sender,
            "from": self.origin,
            "to": branch.title if branch else None,
            "address": branch.address if branch else None,
            "international": self.international,
            "declared_value": self.declared_value,
            "to_pay": self.to_pay,
        }

    def as_dict(self) -> dict[str, Any]:
        """For storage."""
        return {
            **asdict(self),
            "created": _iso(self.created),
            "sent": _iso(self.sent),
            "received": _iso(self.received),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Parcel:
        branch = data.get("branch")
        return cls(
            **{
                **data,
                "branch": Branch(**branch) if branch else None,
                "created": _from_iso(data.get("created")),
                "sent": _from_iso(data.get("sent")),
                "received": _from_iso(data.get("received")),
            }
        )


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def _from_iso(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


def _str(value: Any) -> str:
    if isinstance(value, int) and not isinstance(value, bool):
        return str(value)
    return value.strip() if isinstance(value, str) else ""


def _date(value: Any) -> datetime | None:
    try:
        return datetime.strptime(_str(value), DATE_FORMAT).replace(tzinfo=TZ)
    except ValueError:
        return None


def _amount(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _status(code: Any, international: bool, delivery: str) -> tuple[str, str]:
    if isinstance(code, bool) or not isinstance(code, int):
        return "Невідомо", OTHER
    known = (INTERNATIONAL.get(code) if international else None) or DOMESTIC.get(code)
    if known is None:
        return "Невідомо", OTHER
    name, category = known
    if category == READY and delivery != "branch":
        name = COURIER_READY
    return name, category


def _branch(item: dict[str, Any], delivery: str) -> Branch | None:
    if delivery != "branch":
        return None
    text = _str(item.get("destination_address"))
    if match := BRANCH.match(text):
        if match["number"] != "0":
            place = match["place"].strip()
            return Branch(
                id=f"{match['number']}@{place}",
                number=match["number"],
                place=place,
                address=match["address"],
                kind=match["kind"].strip() or None,
            )
    elif text:
        return Branch(id=text, number=None, place=text)
    if place := _str(item.get("recipientNP")):
        return Branch(id=place, number=None, place=place)
    return Branch(id="unknown", number=None, place=UNKNOWN_BRANCH)


def _to_pay(item: dict[str, Any]) -> float | None:
    """Cash on delivery left, plus the delivery if it's the recipient's to pay."""
    cod = _amount(item.get("cod"))
    if cod is None:
        return None
    left = max(cod - (_amount(item.get("paid_amount_COD")) or 0.0), 0.0)
    if _str(item.get("payer")) == "recipient" and item.get("paid") != 1:
        left += _amount(item.get("serviceCost")) or 0.0
    return round(left, 2)


def parse_parcel(item: Any) -> Parcel | None:
    """Map one shipment; None for what isn't one."""
    if not isinstance(item, dict):
        return None
    shipment_id = _str(item.get("id"))
    kind = _str(item.get("type")) or "internal"
    number = _str(item.get("barcode")) or _str(item.get("parcel_number"))
    if not shipment_id or not number:
        return None

    international = kind == "external" or item.get("international") is True
    delivery = _str(item.get("recipientAddressType"))
    name, category = _status(item.get("status"), kind == "external", delivery)
    sender = item.get("sender")
    sender_name = _str(sender.get("name")) if isinstance(sender, dict) else ""
    return Parcel(
        id=f"{kind}:{shipment_id}",
        number=number,
        status_code=_str(item.get("status")),
        status_name=name,
        category=category,
        international=international,
        delivery=delivery,
        branch=_branch(item, delivery),
        order_number=_str(item.get("parcel_number")) or None,
        created=_date(item.get("createdAt")),
        sent=_date(item.get("firstDepartureStatusDate")),
        received=_date(item.get("receivedStatusDate")),
        sender=sender_name or _str(item.get("company")) or None,
        origin=_str(item.get("senderNP")) or None,
        declared_value=_amount(item.get("declaredValue")),
        to_pay=_to_pay(item),
    )


def parse_parcels(items: list[Any]) -> list[Parcel]:
    """Map shipments, dropping repeats of a parcel (pages can shift)."""
    parcels: dict[str, Parcel] = {}
    for item in items:
        parcel = parse_parcel(item)
        if parcel is not None:
            parcels.setdefault(parcel.key, parcel)
    return list(parcels.values())


def ready_by_branch(parcels: list[Parcel]) -> dict[str, list[Parcel]]:
    """Ready parcels grouped by branch ID."""
    result: dict[str, list[Parcel]] = {}
    for parcel in parcels:
        if parcel.ready and parcel.branch is not None:
            result.setdefault(parcel.branch.id, []).append(parcel)
    return result


def incoming_branches(parcels: list[Parcel]) -> dict[str, Branch]:
    """Branches parcels go to, whatever their status."""
    return {
        parcel.branch.id: parcel.branch
        for parcel in parcels
        if parcel.branch is not None
    }
