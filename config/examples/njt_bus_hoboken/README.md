# Example Pack: NJ Transit Bus + Citi Bike (Hoboken, NJ)

This first-party example configures FolioCast for the Hoboken, NJ commuter corridor using:

- **`njt_bus`** (Route 126): Auto-selects the nearest Washington St and Clinton St stops from `site.json` coordinates, or uses explicit `stops` if provided. Uses GTFS-BUS static+realtime and BUSDV2 (`NJT_USERNAME` / `NJT_PASSWORD`, or `NJT_API_USERNAME` / `NJT_API_PASSWORD`), with public NJT GraphQL fallback automatically.
- **`citibike_nyc`**: Auto-discovers nearby Citi Bike NYC/NJ docks via GBFS and sorts stations by e-bike availability and walking distance.
- **`open_meteo`**: Imperial weather and 4-day forecast at `site.json` coordinates.

## Usage

```bash
cp config/examples/njt_bus_hoboken/site.json config/site.json
cp config/examples/njt_bus_hoboken/feeds.json config/feeds.json
```

Optional `.env` credentials for higher-accuracy NJ Transit API tiers:

```bash
NJT_USERNAME=...
NJT_PASSWORD=...
```
