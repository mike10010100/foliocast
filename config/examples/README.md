# FolioCast v2 Configuration Example Packs

FolioCast separates **where you are** (`config/site.json`), **what data feeds you poll** (`config/feeds.json`), **when phases switch** (`config/schedule.json`), and **how dashboards lay out widgets** (`config/dashboards/*.json`).

| Pack | City / Domain | Providers Demonstrated |
| :--- | :--- | :--- |
| [njt_bus_hoboken/](njt_bus_hoboken/) | Hoboken, NJ (Bus + Bikes) | `njt_bus` (Route 126), `citibike_nyc`, `open_meteo` |
| [njt_rail_hoboken/](njt_rail_hoboken/) | Hoboken, NJ (Rail / Train) | `njt_rail` (DepartureVision), `citibike_nyc`, `open_meteo` |
| [path_hoboken/](path_hoboken/) | Hoboken, NJ (5-Tab + PATH) | `path_rail` (RidePATH), `njt_bus`, `njt_rail`, `citibike_nyc`, `open_meteo` |
| [nyc_mta_subway/](nyc_mta_subway/) | New York, NY (MTA Subway + PATH) | Multi-feed RT-only `gtfs` (`A/C/E` + `1/2/3`, no key), `path_rail`, `citibike_nyc` |
| [generic_gtfs_boston/](generic_gtfs_boston/) | Boston, MA (MBTA + Bluebikes) | Generic `gtfs` (Static+RT + `parent_station`), generic `gbfs`, custom dashboard |
| [zurich_metric/](zurich_metric/) | Zürich, CH (Metric Europe) | Metric `site.json`, authenticated `gtfs`, `gbfs` (PubliBike) |
| [home_assistant/](home_assistant/) | Smart Home (Non-Transit) | `http_json` (`${HA_TOKEN}`), `metric_card`, `entity_list` |
