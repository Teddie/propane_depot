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
