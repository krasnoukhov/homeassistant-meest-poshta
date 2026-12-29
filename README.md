# Home Assistant Meest integration

Counts the Meest parcels waiting for you at a branch, one sensor per branch, the ones
still on their way, and the ones you've made in the account but not handed over yet. It reads your account in the Meest Office web cabinet
([24.meest.com](https://24.meest.com/uk/my-parcels)), so parcels show up without typing
in their numbers.

## Highlights

- One entry per account, so every person in the household can have their own. Name it
  after the person: the device becomes "Meest Dmytro" and entity IDs start with
  `meest_poshta_dmytro_`, so they don't clash with Nova Poshta or Ukrposhta entries of
  the same name.
- A sensor per branch with parcels to pick up, named by place and branch number, for
  example `sensor.meest_poshta_dmytro_delivered_parcels_in_kyiv_7`. Its state is the
  number of parcels there; the `parcels` attribute lists their numbers, `branch_number`
  and `address` tell the branch.
- `sensor.meest_poshta_dmytro_incoming_parcels_in_transit` counts the parcels on their
  way to you, a courier's ready-to-deliver ones included. With branches picked in
  **Configure**, only the ones going there count.
- `sensor.meest_poshta_dmytro_parcels_to_send` counts the parcels made in your account
  (status 2, "Створено") that you haven't handed over yet. Parcels a shop makes for you
  are in its account, not yours, so they never count here.
- All of them have a `details` attribute: per parcel its number and order number,
  status and status code, contents (`description`, as the sender typed it), when it was
  created, sent, `expected` and received, `returns_on`, the sender and recipient, where
  from, the branch it goes to, whether it's international, its declared value and what's
  left to pay. It isn't kept in history. The two sensors above also have
  `next_expected`, the earliest expected delivery. Dates are Kyiv times with their
  offset.
- `expected` is the planned delivery date the parcel's page shows, for parcels on their
  way and to send. `returns_on` is the day Meest's storage of a parcel at its branch
  ends, after which it goes back unless you extend it; Meest has it for domestic parcels
  only. Each comes from one more request per parcel; if it fails, the parcel keeps the
  last known date.
- `sensor.meest_poshta_dmytro_last_update` tells when Meest last answered.
- A `meest_poshta_parcel_status` event fires when a parcel's status changes or a new one
  shows up. Its data is the parcel's `details`, plus `entry_id`, `direction`
  (`incoming`) and `previous_status_code`. Statuses are remembered across restarts, so
  a restart neither repeats nor misses an event.
- A branch's sensor appears with its first parcel and stays after you pick everything
  up, at 0 until the next one arrives.
- **Configure** picks the branches to have sensors for (none picks all of them), and
  **Show in English**: statuses and the places parcels come from in English rather than
  Meest's Ukrainian. It starts on for a new entry when Home Assistant isn't set to
  Ukrainian.
- While Meest doesn't answer, sensors keep the last known parcels for up to a day, also
  across a Home Assistant restart.
- Signing in here doesn't sign the Meest app out.

### Statuses

Status codes and names are the ones the web cabinet shows. Domestic and international
parcels number them differently:

| Code | Domestic | International |
| --- | --- | --- |
| 2 | Створено | Створено |
| 3, 5, 9 | В дорозі | |
| 4 | Готове до видачі, or Готове до доставки for the courier | |
| 6 | Отримано | Отримано |
| 7 | Відмова | Відмова |
| 8 | Повернено | Повернення |
| 11 | В дорозі | В дорозі Україною |
| 13 | | Відправлено з України |
| 14 | Повернено в Україну | Прибуло в Україну |

A branch's sensor counts parcels with code 4 going to a branch. The cabinet names no
"ready" status for international parcels, so they're assumed to use the domestic 4 too.
International parcels don't name their branch in the cabinet, only the place, so their
sensor is named after the place, for example `…_delivered_parcels_in_odesa`.

Meest gives dates without a time zone. They're read as Kyiv time.

```yaml
automation:
  - alias: Meest parcel arrived
    triggers:
      - trigger: event
        event_type: meest_poshta_parcel_status
        event_data:
          category: ready
    actions:
      - action: notify.notify
        data:
          message: "{{ trigger.event.data.number }} from {{ trigger.event.data.sender }} is at {{ trigger.event.data.to }}"
```

## Installation

[![Open your Home Assistant instance and open a repository inside the Home Assistant Community Store.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=krasnoukhov&repository=homeassistant-meest-poshta&category=Integration)

Open the repository in HACS with the button above, or search HACS for **Meest** and pick
`krasnoukhov/homeassistant-meest-poshta`. Download it and restart Home Assistant.

The domain is `meest_poshta`, so it can sit next to
[ha-meest](https://github.com/ha-parcel-integrations/ha-meest), which uses `meest`.

## Setup

Meest has no public API for your own parcels, and the app allows one session per
account: signing in anywhere else signs the app out. The web cabinet has its own
sessions, so the integration takes one of those over:

1. Open [24.meest.com](https://24.meest.com/uk/my-parcels) in a private window and sign
   in with your phone number.
2. Open the browser's developer tools → **Application** → **Cookies** →
   `https://24.meest.com`.
3. In Home Assistant, add the **Meest** integration and paste the value of
   `refresh_token`. The whole cookie line works too.
4. Close the private window without signing out: signing out would end the session.

The integration never asks for your password and never signs in by itself (the sign-in
has a reCAPTCHA). It reads the parcel list every 15 minutes.

Each renewal of the session gives a new `refresh_token` and cancels the old one, so the
one you pasted stops working in the browser once Home Assistant has it. The session lasts
7 days from its last renewal, and Home Assistant renews it every day. It asks to sign in
again only if it was off for more than a week, or the session was ended: then it shows a
repair, and you repeat the steps above under **Reconfigure**. Network errors and Meest's
own outages don't ask for a new token; the integration just tries again.

## Diagnostics

Diagnostics show the last HTTP status, how many records Meest returned, parcel counts,
statuses and how many parcels have dates, the tokens' expiry and a short fingerprint of each. They don't include the
tokens or any parcel.
