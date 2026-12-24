# Vy Delay Tracker

Once a morning it reads Entur's SIRI-ET archive for Vy (VYG), finds trips on your configured routes that arrived more than 30 minutes late (or were cancelled and the next train was more than 30 minutes late), pushes a notification, and lists them in the HA sidebar with a pre-filled Vy claim link and claim tracking (Unclaimed, Submitted with Vy claim ID, Paid with NOK amount, No compensation, or Ignored).

## Install

Add this repository URL in Home Assistant under Settings > Add-ons > Add-on store > menu > Repositories, then install **Vy Delay Tracker**.

Or copy the `vy-delay-tracker` folder to your HAOS `/addons` share and reload the add-on store.

## Settings

Configure notifications, scan time, pass price, contact details, and tracked routes directly inside the **Vy Delays** sidebar UI (Settings tab). Initial defaults are seeded once from the add-on options on first launch, and changes take effect immediately without restarting the add-on.

Claims and settings are stored in `/data/claims.db`. The deadline shown is 3 months after the trip.
