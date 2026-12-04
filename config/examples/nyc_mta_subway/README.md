# NYC MTA Subway + PATH + Citi Bike Example Pack

Demonstrates FolioCast's upgraded generic GTFS-RT engine (`type: "gtfs"`) polling **multiple MTA Subway protobuf divisions** (`nyct/gtfs-ace` + `nyct/gtfs` for 1/2/3) in **realtime-only mode** (zero API keys, zero static zip required), aggregating multi-platform stop IDs (`A31N` + `132N`) into directional rapid-transit cards alongside **14th St PATH** (`path_rail`) and **Citi Bike**.

## Usage

```bash
cp config/examples/nyc_mta_subway/site.json config/site.json
cp config/examples/nyc_mta_subway/feeds.json config/feeds.json
cp config/examples/nyc_mta_subway/schedule.json config/schedule.json
mkdir -p config/dashboards
cp config/examples/nyc_mta_subway/dashboards/mta_subway.json config/dashboards/
```

## Extending to Other MTA Feeds (LIRR, Metro-North, MTA Bus)

- **Other Subway Divisions** (all keyless):
  - `nyct%2Fgtfs-bdfm` (B/D/F/M), `nyct%2Fgtfs-nqrw` (N/Q/R/W), `nyct%2Fgtfs-l` (L), `nyct%2Fgtfs-g` (G), `nyct%2Fgtfs-jz` (J/Z), `nyct%2Fgtfs-si` (SIR).
- **LIRR / Metro-North** (keyless GTFS Static + RT):
  - LIRR: `static_url: "https://rrgtfsfeeds.s3.amazonaws.com/gtfslirr.zip"`, `trip_updates_url: "https://api-endpoint.mta.info/Dataservice/mtagtfsfeeds/lirr%2Fgtfs-lirr"`, `mode: "rail"`.
  - Metro-North: `static_url: "https://rrgtfsfeeds.s3.amazonaws.com/gtfsmnr.zip"`, `trip_updates_url: "https://api-endpoint.mta.info/Dataservice/mtagtfsfeeds/mnr%2Fgtfs-mnr"`, `mode: "rail"`.
- **MTA Bus Time** (uses `${ENV_VAR}` interpolation in query string):
  - `trip_updates_url: "https://gtfsrt.prod.obanyc.com/tripUpdates?key=${MTA_BUS_KEY}"` (set `MTA_BUS_KEY` in `.env`).
