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
