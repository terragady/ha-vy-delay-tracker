# Vy Delay Tracker

Once a morning it reads Entur's SIRI-ET archive for Vy (VYG), finds trips on your configured routes that arrived more than 30 minutes late (or were cancelled and the next train was more than 30 minutes late), pushes a notification, and lists them in the HA sidebar with a pre-filled Vy claim link and claim tracking (Unclaimed, Submitted with Vy claim ID, Paid with NOK amount, No compensation, or Ignored).

## Install

Add this repository URL in Home Assistant under Settings > Add-ons > Add-on store > menu > Repositories, then install **Vy Delay Tracker**.

Or copy the `vy-delay-tracker` folder to your HAOS `/addons` share and reload the add-on store.

## Options

- `notify_service`: the mobile app notify service, e.g. `notify.mobile_app_my_phone`.
- `scan_time`: local time for the daily scan. The last 3 finished days are scanned, so missed days catch up.
- `pass_price`: price of your 30-day pass in NOK. Used only to show the expected amount (50% of price / 30, capped at 50% of price per 30 days).
- `contact_name`, `contact_email`: pre-filled in the Vy form. The bank account is not stored; enter it on vy.no.
- `trips`: one entry per direction. `from_name` / `to_name` must match the station name in Entur data without the "stasjon" suffix. `from_nsr` / `to_nsr` are NSR StopPlace ids. `lines` are the line names to check (e.g. `R13`, `R13x`).

Claims are stored in `/data/claims.db`. The deadline shown is 3 months after the trip.
