# Vy Delay Tracker

Tracks Vy train delays and cancellations that qualify for compensation (> 30 minutes late at destination) using Entur's daily SIRI-ET archive.

## Setup

1. Start the app and enable **Show in sidebar**.
2. Open **Vy Delays** in the sidebar and click **Settings**.
3. Pick your mobile app notify service (for example `notify.mobile_app_my_phone`) and click **Test** to verify delivery. Optionally set your daily scan time, 30-day pass price, Vy contact name/email, and 11-digit Norwegian bank account number for autofill.
4. Under **Tracked routes**, search for your From and To stations. Direct Vy train lines are suggested automatically (leave lines blank to track all Vy lines between those stations).
5. Optionally run **Backfill last 30 days** or **90 days** in Settings to pull in recent qualifying delays right away without sending push notifications.

Settings saved in the **Settings** tab are stored in `/data/claims.db` (which is included in Home Assistant add-on backups) and take effect right away without restarting. Note that Vy's claim form query parameters are not an official public API; if Vy ever changes the form, use the **Copy** button on any card to paste the trip details manually.

## Workflow

1. Each morning at your chosen scan time, the app scans recent finished operating days in Entur's Vy archive (automatically catching up up to 14 days if Home Assistant was offline) and sends a push notification if new qualifying trips are found.
2. Open **Vy Delays** and click **Open Vy form** on a trip you took. The Vy compensation form opens with manual journey mode, stations, date, time, and the exact train pre-selected.
3. Attach your ticket screenshot (for example from the Ruter app), verify your bank account number, and submit on vy.no.
4. Paste the Vy claim ID back into the card to mark it **Submitted** (or use **Ignore** / bulk checkboxes for trains you did not take). Claims waiting 6+ weeks without a reply get an aging badge.
5. Once Vy replies, enter the paid NOK amount (marks it **Paid**) or set status to **No compensation**.
6. Check the **Stats** tab for monthly/weekly payouts, 30-day cap progress, approval rate, per-line and departure-hour breakdowns, or **Download CSV**.
