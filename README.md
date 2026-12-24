# Vy Delay Tracker (Home Assistant App / Add-on)

[![Open your Home Assistant instance and show the add add-on repository dialog with a specific repository URL pre-filled.](https://my.home-assistant.io/badges/supervisor_add_addon_repository.svg)](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2Fterragady%2Fha-vy-delay-tracker)

A lightweight Home Assistant app (add-on) for Norwegian Vy train commuters. Every morning it scans Entur's public SIRI-ET archive for Vy (`VYG`), detects confirmed delays and cancellations that qualify for compensation under Vy's price reduction rules (> 30 minutes late at destination), sends a push notification to your phone, and gives you a sidebar UI with pre-filled Vy claim links, claim tracking, and payout statistics.

## Features

- **Daily automatic scan:** Reads Entur's daily Vy archive in memory (no raw files stored on disk) with a 3-day lookback and automatic deduplication.
- **Delay and cancellation rules:** Flags trains arriving more than 30 minutes late, plus cancelled trains where the next running Vy train on the route arrived more than 30 minutes after the cancelled train's scheduled arrival.
- **Pre-filled Vy claim links:** Opens Vy's compensation form with `ticketInputType=MANUAL`, stations, date, departure time, and exact train already selected so you only attach your ticket screenshot and submit.
- **Push notifications:** Sends a summary push via Home Assistant's `notify` service that opens straight into the sidebar UI.
- **Sidebar UI (Ingress):**
  - Filter delays by status, train line, and station, with pagination and one-click Ignore/Restore.
  - Track Vy claim IDs, paid NOK amounts, and rejections ("No compensation").
  - **Stats tab:** Total, monthly, and weekly payouts, 30-day 50% pass cap progress, Vy approval rate, worst delays, per-line breakdown, and delays by weekday.
  - **In-app Settings tab:** Toggle routes on/off, add new routes with live Entur station search (auto-fills NSR StopPlace IDs), and edit notification/contact/pass settings without restarting.

## Installation

1. Click the **Add Repository** button above, or in Home Assistant go to **Settings > Apps > Add-on store > menu (top right) > Repositories** and add:
   ```
   https://github.com/terragady/ha-vy-delay-tracker
   ```
2. Install **Vy Delay Tracker**, start it, and turn on **Show in sidebar**.
3. Open **Vy Delays** in the sidebar, go to **Settings**, pick your phone's notify service, set your 30-day pass price (optional), and tick/add the routes you commute on.

## Compensation rules (summary)

Under Vy's terms for regional/local trains (including commuters riding Vy trains on a Ruter 30-day pass), arrival more than 30 minutes late qualifies for 50% of one day's ticket value (pass price / 30), capped at 50% of the pass price per 30-day period, with a 3-month claim deadline. Check [vy.no](https://www.vy.no/kundeservice/prisavslag-og-erstatning) for current rules.

## Data and privacy

- Delay data comes from [Entur's public SIRI-ET archive](https://data.entur.no/) licensed under NLOD (Norwegian Licence for Open Government Data).
- All claims and settings stay locally on your Home Assistant machine in `/data/claims.db` (included in HA add-on backups).
- Bank account autofill is optional (blank by default), stored locally in `/data/claims.db`, and never sent in push notifications. If entered, it is passed in the Vy form URL when you click **Open Vy form** (which appears in browser history).
- Note: Vy's form prefill uses query parameters observed on vy.no rather than an official API; if Vy changes the form layout, each card also includes a **Copy** button to paste trip details manually.

## License

[MIT](LICENSE)
