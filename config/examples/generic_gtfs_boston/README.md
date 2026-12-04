# Example Pack: Generic GTFS + GBFS (Boston, MA — MBTA & Bluebikes)

Demonstrates FolioCast running in an arbitrary external city without writing any Python code:

- **`gtfs` (`mbta_transit`)**: Standard GTFS Static zip + GTFS-Realtime `TripUpdates.pb` and `VehiclePositions.pb` from MBTA.
- **`gbfs` (`bluebikes`)**: Standard GBFS v2.3 auto-discovery (`gbfs.json`) for Boston Bluebikes docks near `site.json` coordinates.
- **`open_meteo` (`weather`)**: Local weather automatically keyed to Boston coordinates.
- **`dashboards/boston_commute.json`**: Custom declarative v2 dashboard binding `mbta_transit` and `bluebikes` feeds.

## Usage

```bash
cp config/examples/generic_gtfs_boston/site.json config/site.json
cp config/examples/generic_gtfs_boston/feeds.json config/feeds.json
cp config/examples/generic_gtfs_boston/schedule.json config/schedule.json
mkdir -p config/dashboards
cp config/examples/generic_gtfs_boston/dashboards/boston_commute.json config/dashboards/
```
