"""Turns Meest Office's shipments into parcels; nothing else reads the raw API."""

from __future__ import annotations

from dataclasses import asdict, dataclass, fields, replace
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

INCOMING = "incoming"
SENT = "sent"

# Statuses as the site names them, with our English: (name, English,
# category). Domestic ("internal") parcels number them one way, international
# ("external") ones another.
DOMESTIC: dict[int, tuple[str, str, str]] = {
    1: ("Не створено", "Not created", CREATED),
    2: ("Створено", "Created", CREATED),
    3: ("В дорозі", "On the way", IN_TRANSIT),
    4: ("Готове до видачі", "Ready for pickup", READY),
    5: ("В дорозі", "On the way", IN_TRANSIT),
    6: ("Отримано", "Received", RECEIVED),
    7: ("Відмова", "Refused", REFUSED),
    8: ("Повернено", "Returned", RETURNED),
    9: ("В дорозі", "On the way", IN_TRANSIT),
    10: ("Видалено", "Deleted", OTHER),
    11: ("В дорозі", "On the way", IN_TRANSIT),
    12: ("Втрачено", "Lost", OTHER),
    14: ("Повернено в Україну", "Returned to Ukraine", RETURNED),
    15: ("Утилізовано", "Disposed of", OTHER),
}
INTERNATIONAL: dict[int, tuple[str, str, str]] = {
    2: ("Створено", "Created", CREATED),
    6: ("Отримано", "Received", RECEIVED),
    7: ("Відмова", "Refused", REFUSED),
    8: ("Повернення", "Being returned", RETURNED),
    11: ("В дорозі Україною", "On the way in Ukraine", IN_TRANSIT),
    13: ("Відправлено з України", "Sent from Ukraine", IN_TRANSIT),
    14: ("Прибуло в Україну", "Arrived in Ukraine", IN_TRANSIT),
}
UNKNOWN = ("Невідомо", "Unknown", OTHER)
# The site's map has no "ready" for international parcels; they're assumed to
# use the domestic codes for the rest, 4 included
COURIER_READY = ("Готове до доставки", "Ready for delivery")

# "Партнерське №119 м.Крихівці, вул. Слобідська, 2"; "№0 м.Львів, …" stands
# for an international parcel's branch not known yet
BRANCH = re.compile(
    r"^(?P<kind>[^№]*?)\s*№\s*(?P<number>\d+)\s+"
    r"(?:(?:смт|с-ще|м|с)(?:\.\s*|\s+))?(?P<place>[^,]+?)\s*(?:,\s*(?P<address>.+))?$"
)
UNKNOWN_BRANCH = "Unknown branch"
UNKNOWN_BRANCH_ID = "unknown"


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
    """An incoming parcel, or one to send."""

    id: str
    number: str
    status_code: str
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
    description: str | None = None
    recipient: str | None = None
    # From the parcel's page, not the list: see the coordinator
    expected: datetime | None = None
    returns_on: datetime | None = None
    # INCOMING, or SENT for one made in the account and not handed over
    direction: str = INCOMING

    @property
    def key(self) -> str:
        """Tells parcels apart, also in storage."""
        return self.id if self.direction == INCOMING else f"{SENT}:{self.id}"

    @property
    def kind(self) -> str:
        """The API's type: internal (domestic) or external."""
        return self.id.partition(":")[0]

    @property
    def shipment_id(self) -> str:
        return self.id.partition(":")[2]

    @property
    def ready(self) -> bool:
        """Waiting at its branch."""
        return (
            self.direction == INCOMING
            and self.category == READY
            and self.delivery == "branch"
        )

    @property
    def in_transit(self) -> bool:
        """On its way, a courier's ready-to-deliver one too."""
        return self.direction == INCOMING and (
            self.category == IN_TRANSIT
            or (self.category == READY and self.delivery != "branch")
        )

    @property
    def to_send(self) -> bool:
        return self.direction == SENT and self.category == CREATED

    def status(self, english: bool = False) -> str:
        code = int(self.status_code) if self.status_code.isdigit() else None
        name, name_en, _ = _known(code, self.kind == "external")
        if self.category == READY and self.delivery != "branch":
            name, name_en = COURIER_READY
        return name_en if english else name

    def details(self, english: bool = False) -> dict[str, Any]:
        """What the sensors' details attribute and the status event show."""
        branch = self.branch
        origin = self.origin
        if english and origin:
            origin = translit(origin, UkrainianKMU)
        return {
            "number": self.number,
            "order_number": self.order_number,
            "status": self.status(english),
            "status_code": self.status_code,
            "category": self.category,
            "description": self.description,
            "created": _iso(self.created),
            "sent": _iso(self.sent),
            "expected": _iso(self.expected),
            "received": _iso(self.received),
            "returns_on": _iso(self.returns_on),
            "sender": self.sender,
            "recipient": self.recipient,
            "from": origin,
            "to": branch.title if branch else None,
            "address": branch.address if branch else None,
            "international": self.international,
            "declared_value": self.declared_value,
            "to_pay": self.to_pay,
        }

    def with_dates(
        self, expected: datetime | None, returns_on: datetime | None
    ) -> Parcel:
        return replace(self, expected=expected, returns_on=returns_on)

    def as_dict(self) -> dict[str, Any]:
        """For storage."""
        return {
            **asdict(self),
            **{key: _iso(getattr(self, key)) for key in DATES},
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Parcel:
        # Skips what older versions stored and this one doesn't have
        known = {field.name for field in fields(cls)}
        branch = data.get("branch")
        return cls(
            **{
                **{key: value for key, value in data.items() if key in known},
                "branch": Branch(**branch) if branch else None,
                **{key: _from_iso(data.get(key)) for key in DATES},
            }
        )


DATES = ("created", "sent", "received", "expected", "returns_on")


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


def _known(code: int | None, international: bool) -> tuple[str, str, str]:
    if code is None:
        return UNKNOWN
    known = (INTERNATIONAL.get(code) if international else None) or DOMESTIC.get(code)
    return known or UNKNOWN


def parse_date(value: Any) -> datetime | None:
    """A date from a parcel's page: ISO, with or without a time, or dd.mm.yyyy."""
    text = _str(value)
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        try:
            parsed = datetime.strptime(text, "%d.%m.%Y")
        except ValueError:
            return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=TZ)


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
    return Branch(id=UNKNOWN_BRANCH_ID, number=None, place=UNKNOWN_BRANCH)


def _to_pay(item: dict[str, Any]) -> float | None:
    """Cash on delivery left, plus the delivery if it's the recipient's to pay."""
    cod = _amount(item.get("cod"))
    if cod is None:
        return None
    left = max(cod - (_amount(item.get("paid_amount_COD")) or 0.0), 0.0)
    if _str(item.get("payer")) == "recipient" and item.get("paid") != 1:
        left += _amount(item.get("serviceCost")) or 0.0
    return round(left, 2)


def _name(person: Any) -> str:
    return _str(person.get("name")) if isinstance(person, dict) else ""


def parse_parcel(item: Any, direction: str = INCOMING) -> Parcel | None:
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
    code = item.get("status")
    code = code if isinstance(code, int) and not isinstance(code, bool) else None
    category = _known(code, kind == "external")[2]
    return Parcel(
        id=f"{kind}:{shipment_id}",
        number=number,
        status_code=_str(code),
        category=category,
        international=international,
        delivery=delivery,
        branch=_branch(item, delivery),
        order_number=_str(item.get("parcel_number")) or None,
        created=_date(item.get("createdAt")),
        sent=_date(item.get("firstDepartureStatusDate")),
        received=_date(item.get("receivedStatusDate")),
        sender=_name(item.get("sender")) or _str(item.get("company")) or None,
        origin=_str(item.get("senderNP")) or None,
        declared_value=_amount(item.get("declaredValue")),
        to_pay=_to_pay(item),
        description=_str(item.get("description")) or None,
        recipient=_name(item.get("recipient")) or None,
        direction=direction,
    )


def parse_parcels(items: list[Any], direction: str = INCOMING) -> list[Parcel]:
    """Map shipments, dropping repeats of a parcel (pages can shift)."""
    parcels: dict[str, Parcel] = {}
    for item in items:
        parcel = parse_parcel(item, direction)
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
    """Branches incoming parcels go to, whatever their status."""
    return {
        parcel.branch.id: parcel.branch
        for parcel in parcels
        if parcel.branch is not None and parcel.direction == INCOMING
    }
