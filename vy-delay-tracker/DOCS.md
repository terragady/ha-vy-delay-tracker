# Vy Delay Tracker

Tracks Vy train delays and cancellations that qualify for compensation (> 30 minutes late at destination) using Entur's daily SIRI-ET archive.

## Setup

1. Start the app and enable **Show in sidebar**.
2. Open **Vy Delays** in the sidebar and click **Settings**.
3. Pick your mobile app notify service (for example `notify.mobile_app_my_phone`), set your daily scan time, and optionally enter your 30-day pass price, Vy contact name/email, and 11-digit Norwegian bank account number for autofill.
4. Under **Tracked routes**, tick the routes you want to monitor, remove ones you do not need, or add new routes using the built-in station search.

Settings saved in the **Settings** tab are stored in `/data/claims.db` and take effect right away without restarting.

## Workflow

1. Each morning at your chosen scan time, the app checks the last 3 finished operating days in Entur's Vy archive and sends a push notification if new qualifying trips are found.
2. Open **Vy Delays** and click **Open Vy form** on a trip you took. The Vy compensation form opens with manual journey mode, stations, date, time, and the exact train pre-selected.
3. Attach your ticket screenshot (for example from the Ruter app), add your bank account number, and submit on vy.no.
4. Paste the Vy claim ID back into the card to mark it **Submitted** (or click **Ignore** for trains you did not take).
5. Once Vy replies, enter the paid NOK amount (marks it **Paid**) or set status to **No compensation**.
6. Check the **Stats** tab for monthly/weekly payouts, 30-day cap progress, approval rate, and line breakdowns.
