# Changelog

## 0.5.1

- Added partial-cancellation details to the card note (e.g. `Cancelled from Kløfta · Replacement R13 ...` or `Cancelled to Kløfta · ...`) when only part of a train's route was cancelled.

## 0.5.0

- Grouped overlapping tracked routes on the same train into a single card with a quick **Matched legs** switcher (automatically updates departure/arrival times, delay badge, and the **Open Vy form** link without duplicate cards or double-counted stats/notifications).
- Added automatic SQLite migration (`user_version = 3`) to consolidate existing claims by train ID while preserving statuses, claim IDs, and payouts.

## 0.4.5

- Added a **Reset claims history** button in Settings with a confirmation dialog (clears saved delays and payout history while preserving settings and tracked routes).

## 0.4.4

- Fixed UTC to Oslo local time conversion for Entur's v2 SIRI-ET daily archive (displayed departure/arrival times and pre-filled Vy claim links were previously 1 hour early in winter / 2 hours in summer).
- Added an automatic SQLite migration (`user_version = 2`) that fixes timestamps and Vy claim links on existing stored claims without losing statuses, claim IDs, or payouts.

## 0.4.3

- Enabled pre-built multi-arch Docker images (`ghcr.io/terragady/vy-delay-tracker-{arch}`) for faster installs and updates.

## 0.4.2

- Removed colored left stripe from delay cards for a cleaner uniform border.
- Formatted the header timestamp in plain language (e.g. `Checked yesterday at 15:25 · data through 23 Dec`).
- Displayed the running add-on version at the bottom of the Settings tab.

## 0.4.1

- Split frontend into clean `index.html`, `styles.css`, and `app.js` with `Cache-Control: no-cache` so updates show up immediately.
- Redesigned UI layout and styling: fixed stretched Settings inputs, organized General settings into clean 2-column sections, added status-colored accents on delay cards, and refined dark/light theme contrast.

## 0.4.0

- Added automatic catch-up scanning (up to 14 days after downtime), background 30/90-day backfill with live progress bar, scan health banner, and a **Test notification** button in Settings.
- Added claim search (claim ID, route, date), bulk Ignore checkboxes, **Copy** claim summary button, **Download CSV** export, `submitted_at` aging badges (6+ weeks without reply), and **By departure hour** stats.
- Reliability & safety fixes: prevented lost notifications when no notify service is set, added clean `SIGTERM` shutdown, hardened scheduler loop and malformed CSV row handling, fixed route toggle/remove index race, added Settings initial-load retry card, tightened API validation, added `panel_admin: true` and `noreferrer`.
- Public-ready defaults: fresh installs now start with an empty route list and an onboarding prompt (existing databases keep their routes untouched). Added automated CSV fixture tests and GitHub Actions CI + GHCR build workflow.

## 0.3.3

- Auto-suggests direct Vy train lines from Entur when adding a route (clickable line chips).
- Leaving train lines blank now tracks all Vy lines between the chosen stations.

## 0.3.2

- Added loading spinners across Delays, Stats, Settings, station search, and scan/save actions, plus retryable error states.
- Hardened backend for Home Assistant: restricted port 8099 to Supervisor Ingress (`172.30.32.2`), added single-flight scan lock, moved route processing outside the DB lock, added explicit transactions, POST size limits, and socket timeouts.
- Fixed overnight train departure date in Vy claim links and DST elapsed-time math.
- Fixed frontend race conditions on rapid filter/search clicks and concurrent route toggles.

## 0.3.1

- Added optional 11-digit Norwegian bank account autofill in Settings (passed in the Vy form link, never in push notifications).

## 0.3.0

- Added custom app icon and logo.
- Added one-click Ignore / Restore button on every delay card.
- Added Stats tab with total, monthly, and weekly payouts, 30-day pass cap progress, Vy approval/rejection counts, per-line stats, worst delay, and delays by day of week.
- Added repository documentation, DOCS.md, and MIT license.

## 0.2.0

- Added in-app Settings tab with auto-discovered HA notify services and instant save (no restart needed).
- Added route manager with enable/disable checkboxes and live Entur station autocomplete.
- Added color-coded train line tags, line and station filters, summary stats bar, and pagination.

## 0.1.2

- Included `ticketInputType=MANUAL` in Vy claim URLs so Vy automatically loads the departure list and pre-selects the train.

## 0.1.1

- Fixed `SUPERVISOR_TOKEN` lookup under s6-overlay and capped push notification preview lines.

## 0.1.0

- Initial release.
