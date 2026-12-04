# Example Pack: NJ Transit Rail (Hoboken Terminal / DepartureVision)

Configures FolioCast with **NJ Transit Rail** (`transit_rail`) as the primary departure board, showing live train numbers, track assignments, destinations, line names, and status badges (`BOARDING`, `DELAYED`, `ON TIME`, `CANCELLED`).

- Uses NJT RAILDATA (`NJT_RAIL_USERNAME` / `NJT_RAIL_PASSWORD`) when configured, with automatic fallback to public NJ Transit GraphQL DepartureVision.
- Supports any 2-letter NJ Transit station code (`HB` Hoboken, `NY` NY Penn, `SE` Secaucus Jct, `NP` Newark Penn, `SU` Summit, `PR` Princeton Jct, etc.) and optional `lines` filtering.

## Usage

```bash
cp config/examples/njt_rail_hoboken/site.json config/site.json
cp config/examples/njt_rail_hoboken/feeds.json config/feeds.json
cp config/examples/njt_rail_hoboken/schedule.json config/schedule.json
```
