# Modular Dashboard Examples

This directory contains reference templates demonstrating how to create custom e-ink dashboards using FolioCast's declarative layout DSL.

## Usage

To activate any custom dashboard:
1. Copy the desired `.json` specification file into `config/dashboards/`:
   ```bash
   cp config/dashboards.example/bus_focus.json config/dashboards/my_bus_board.json
   ```
2. Update the `"id"` field inside the JSON file to match the filename (e.g. `"my_bus_board"`). The FolioCast server automatically detects and registers the new dashboard without restarting.
3. Access the dashboard via:
   - Web preview: `http://localhost:8000/?view=my_bus_board`
   - Direct image: `http://localhost:8000/dashboard.png?view=my_bus_board` (or `/dashboards/my_bus_board.png`)
   - API spec: `http://localhost:8000/dashboards/my_bus_board`

## Layout Nodes & Widgets

Custom dashboards use a JSON tree structure with flexible containers and widgets:

- **Containers**:
  - `vstack`: Vertical container allocating children with optional `flex`, `height`/`width`, `padding`, `padding_x`, `padding_y`, and `gap`.
  - `hstack`: Horizontal row dividing children with column gaps.
  - `box` (alias `card`): Card wrapper with borders, optional background fill, corner radius, and padding.
- **Universal Widgets**:
  - `header`: Standard top status header with route/category badge, title, subtitle, clock, date, brightness button, and battery indicator.
  - `metric_card`: Single telemetry readout with value, unit, subtitle, badge, and optional precipitation progress gauge.
  - `entity_list`: Tabular list of items with status pills and timestamps.
  - `text_notice`: Full-width banner or announcement box.
  - `button_bar` (alias `status_strip`): Bottom touch bar matching Kindle hardware touch zones.
- **Specialized Transit & Weather Widgets**:
  - `weather_hero` (alias `weather`): Prominent temperature readout, feels-like, 3-column telemetry grid on tall displays, and vector condition glyph.
  - `weather_forecast` (alias `forecast`): Multi-day extended weather outlook strip.
  - `bus_hero`: Route 126 bus departure countdown cards.
  - `bus_bar`: Compact single-line bus arrivals strip.
  - `citibike_hero` (alias `citibike_grid`): Large Citi Bike station inventory cards.
  - `citibike_bar`: Compact single-line Citi Bike dock availability strip.
