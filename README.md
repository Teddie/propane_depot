# Propane Depot

A Home Assistant custom integration that monitors propane tank levels from Propane Depot.

## Installation

### HACS (Recommended)

1. Add this repository as a custom repository in HACS
2. Search for "Propane Depot" and install
3. Restart Home Assistant
4. Go to Settings > Integrations > Add Integration > Propane Depot

### Manual

Copy the `custom_components/propane_depot` directory to your Home Assistant `config/custom_components/` directory.

### Version 1.0.1

Fixes login after Propane Depot added a CSRF token to its login form. Failed
logins and unexpected tank pages now report errors instead of silently loading
zero tanks. Update the integration in HACS and restart Home Assistant to load
the fix; existing credentials and sensor IDs are preserved.

## Configuration

Configure via the Home Assistant UI (Settings > Integrations > Add Integration > Propane Depot). You will need your Propane Depot account credentials.

Each login email has its own entry and sensor history. To update a password, open the entry menu and select **Reconfigure**. To monitor a different account, add another Propane Depot entry.

If an older entry was reconfigured with a different email, the integration updates its account identity on setup and preserves its sensor IDs. If another entry already claims that email, Home Assistant displays a setup error on the affected entry. You can keep the working entry and disable the conflicting one to retain both registrations.

### Tank updates

Each successful poll discovers new tanks and creates six sensors for each one. When a tank disappears, its sensors become unavailable. When it returns, the same sensors resume updating. An unreadable field shows as **Unknown**. If the portal returns no readable fill level for any tank, all sensors become unavailable until a poll succeeds.

### Options

After setup, go to Settings > Integrations > Propane Depot > Configure to adjust:

- **Polling interval** — How often tank data is refreshed (1–24 hours, default 12). Propane data changes infrequently, so 12 hours is a good default.
- **Debug mode** — When enabled, detailed tank data (levels, pricing, delivery info) is logged after each poll. To see the output, add the following to your `configuration.yaml`:

```yaml
logger:
  logs:
    custom_components.propane_depot: debug
```

## Development

The API regression tests run against a local HTTP server without Home Assistant:

```bash
python -m pip install aiohttp 'beautifulsoup4>=4.12.0'
python -m unittest discover -s tests -v
```

To also run the Home Assistant config flow, coordinator, and entity registry tests, use a virtual environment with a Python version supported by Home Assistant:

```bash
python -m pip install pytest-homeassistant-custom-component 'beautifulsoup4>=4.12.0'
python -m pytest tests
```
