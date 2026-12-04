# Example Pack: Metric European Transit (Zürich, Switzerland)

Demonstrates FolioCast running outside the United States with full metric units (`°C`, `km/h`, `mm`), an empty `state` field (`display_region` renders as `"Zürich, CH"`), `Europe/Zurich` timezone, authenticated GTFS-RT headers (`${OPENTRANSPORTDATA_KEY}`), and PubliBike GBFS auto-discovery.

## Usage

```bash
cp config/examples/zurich_metric/site.json config/site.json
cp config/examples/zurich_metric/feeds.json config/feeds.json
cp config/examples/zurich_metric/schedule.json config/schedule.json
mkdir -p config/dashboards
cp config/examples/zurich_metric/dashboards/zurich_transit.json config/dashboards/
```

Set `OPENTRANSPORTDATA_KEY` in `.env` (from [opentransportdata.swiss](https://opentransportdata.swiss/)) for live GTFS-RT updates.
