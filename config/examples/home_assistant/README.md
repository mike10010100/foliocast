# Example Pack: Home Assistant Smart Home Status (Non-Transit)

Demonstrates FolioCast as a general-purpose e-ink dashboard with zero transit dependencies:

- Uses `http_json` feeds with `${HA_TOKEN}` environment interpolation in `Authorization: Bearer ${HA_TOKEN}` headers (never stored in plaintext config files).
- Renders KPI tiles with `metric_card` and live state pills with `entity_list`, alongside `open_meteo` outdoor weather and built-in Kindle battery telemetry.

## Usage

```bash
cp config/examples/home_assistant/feeds.json config/feeds.json
mkdir -p config/dashboards
cp config/examples/home_assistant/dashboards/home_status.json config/dashboards/
```

Set `HA_TOKEN=<your_long_lived_access_token>` in `.env`, then preview at `http://localhost:8000/?view=home_status`.
