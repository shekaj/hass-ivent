# i-Vent Smart Ventilation

Home Assistant integration for **i-Vent** Smart Ventilation systems on your local network. Control runs over LAN UDP (port `1028`). There is no cloud dependency for day-to-day use. The integration is built on [`pyivent`](https://github.com/shekaj/pyivent).

## Prerequisites

- **Home Assistant 2026.11 or newer**, with the built-in [Marketplace](https://www.home-assistant.io/integrations/marketplace/) integration
- Home Assistant on the **same LAN/subnet** as the i-Vent system, with UDP broadcast to your ventilation subnet (port `1028` must be reachable from the host running Home Assistant)

## Installation

### Marketplace (recommended)

1. Browse to your Home Assistant instance.
2. Go to **Settings** → **Marketplace**.
3. The first time you use the Marketplace, accept the community-content notice so installs are allowed.
4. If this integration is not in the catalog yet, add it as a custom repository:
   - Select **Add from link** (upper right).
   - Enter `https://github.com/shekaj/hass-ivent` (or `shekaj/hass-ivent`).
   - Select **Add**, then open the repository and select **Install**.
5. If it already appears in the catalog, search for **i-Vent Smart Ventilation** and select **Install**.

Prefer a **published release**. Review the version in the Install dialog before confirming. Avoid installing from the default branch (`main`) when a release is available — use **Install another version** on the repository page if needed.

After installation, the setup flow usually opens automatically. If not, add the integration under **Settings** → **Devices & services**.

### Manual installation

Copy the `custom_components/ivent` folder from this repository into your Home Assistant configuration directory:

`config/custom_components/ivent`

Restart Home Assistant, then add **i-Vent Smart Ventilation** under **Settings** → **Devices & services**.

## Configuration

1. Go to **Settings** → **Devices & services**.
2. Select **Add integration** and search for **i-Vent Smart Ventilation**.
3. Choose how to connect:

### Auto-discovery (recommended)

Select **Auto-discovery**, then change a setting on an i-Vent remote (for example speed or mode). Home Assistant listens on the local network for the location to announce itself, captures the Location ID and local address, and verifies connectivity.

If discovery times out or cannot finish, you can retry or continue with manual entry. A Location ID captured during a partial discovery is pre-filled on the manual form when available.

### Manual configuration

Select **Manual entry** when auto-discovery is not practical (for example no remotes nearby, or you already know the Location ID):

| Field | Description |
| --- | --- |
| **Location ID** | Identifier for your i-Vent installation. |
| **Local address** | The IPv4 address Home Assistant should use to talk to the ventilation network (choose your LAN adapter from the list). |
| **Broadcast address** | Optional. Defaults to the broadcast address of the selected adapter; change only if directed by your network setup. |

### Reconfiguration

Open **Settings** → **Devices & services** → **i-Vent Smart Ventilation**, open the menu for the config entry, and select **Reconfigure**. There you can choose the **Local address** again (for example after changing network adapters or VPNs).

## Supported functionality

### Devices and entities

**Ventilation groups (remotes)** appear as top-level devices. Each group has one **fan** entity you can use in the UI, automations, and voice assistants:

- **Power:** On / Off
- **Speed:** Low, Medium, High
- **Preset modes:** Heat Recovery, Bypass, Boost, Snooze, Night
- **Airflow direction:** Forward (In) and Reverse (Out)
- **Special mode end:** timestamp sensor for when Boost, Snooze, or Night ends (Unknown when no special mode is active)
- **LED mode** and **Buzzer mode:** configuration selects described below

**Ventilation units** appear as child devices under their group:

- **Sensors (diagnostic):** signal strength (RSSI), firmware version
- **Binary sensors (diagnostic):** connectivity (`alive`), filter
- **Switch (configuration):** reverse airflow
- **Buttons:** identify, mark filter cleaned

Renaming groups or units in Home Assistant is supported and persists across restarts. Renames in Home Assistant are **local to Home Assistant** and are not written back to the i-Vent mobile app.

### LED and buzzer settings

Each group has an **LED mode** and a **Buzzer mode** select that always shows the mode currently set on that group.

- **Changing a group:** the chosen mode is written to that group.
- **Changes made elsewhere:** a mode changed in the i-Vent app or with the remote appears on the next refresh (about 30 seconds).
- **Unsupported modes:** if a group reports Debug or another mode Home Assistant does not offer, the select shows Unknown until you choose a mode.

## Data updates

When the ventilation system changes state (for example speed, mode, or power), updates are reflected in Home Assistant as the system reports them. In addition, the integration refreshes the full device and group list and each group's LED and buzzer modes about every **30 seconds** so new or removed units and changes from the i-Vent app stay in sync.

## Known limitations

- **One config entry per Location ID.** Multiple sites need separate entries (each with its own Location ID).
- **Local network required.** Discovery and control use LAN broadcast. Setups where Home Assistant is isolated from the ventilation LAN—common with Docker Desktop on macOS, many VMs, or strict router rules between subnets—often cannot connect.
- **Renaming** in Home Assistant does not change names in the i-Vent app.

## Troubleshooting

| Symptom | Things to try |
| --- | --- |
| **Auto-discovery** does not finish | Change a setting on a remote while the progress dialog is open; retry discovery, or use **Manual entry**. Confirm the HA host shares a broadcast domain with the ventilation system. |
| **Cannot connect** or **timeout** during setup | For manual entry, confirm Location ID and **Local address**. Ensure the HA host shares a broadcast domain with the ventilation system. |
| Integration stuck **not ready** after startup | Reconfigure **Local address** if adapters changed; confirm LAN/UDP reachability. |
| **Port already in use** | Only one process on the host may bind UDP `1028`. Stop other software using that port. |
| Changes in the i-Vent app not visible | Wait for the next refresh cycle (up to ~30 seconds) or reload the integration. |

Enable debug logging for more detail:

```yaml
logger:
  logs:
    custom_components.ivent: debug
    pyivent: debug
```

## Removing the integration

1. Go to **Settings** → **Devices & services**.
2. Open the **i-Vent Smart Ventilation** card.
3. Open the menu for the config entry and select **Delete**.

Home Assistant removes the associated devices and entities. To remove the integration files, uninstall the repository from the Marketplace or delete `custom_components/ivent` if you installed manually.

## Development

See [CONTRIBUTING.md](CONTRIBUTING.md) for local setup, tests, and contribution guidelines.
