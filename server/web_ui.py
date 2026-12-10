"""FolioCast v2 Web Control Plane UI renderer (extracted from server.py)."""

from __future__ import annotations

import html
import json
import secrets
import urllib.parse
from typing import Any

FAVICON_SVG = (
    "<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'>"
    "<rect width='32' height='32' rx='8' fill='#14161a'/>"
    "<rect x='4.5' y='5.5' width='23' height='21' rx='3' fill='#f4f3ee'/>"
    "<rect x='7' y='8' width='13.5' height='3.5' rx='1' fill='#14161a'/>"
    "<circle cx='23.3' cy='9.8' r='1.8' fill='#f59e0b'/>"
    "<rect x='7' y='13.5' width='8.5' height='10.5' rx='1.4' fill='#14161a'/>"
    "<rect x='17.5' y='13.5' width='7.5' height='4.2' rx='1' fill='#525864'/>"
    "<rect x='17.5' y='19.8' width='7.5' height='4.2' rx='1' fill='#9ca3af'/>"
    "</svg>"
)
FAVICON_DATA_URI = "data:image/svg+xml," + urllib.parse.quote(
    FAVICON_SVG, safe=" /:=',.-"
)

_SCREEN_SPECS: dict[str, tuple[str, str, int, int]] = {
    "pw5": ("PW5 (1648×1236)", "&kindle=pw5&w=1648&h=1236&rotate=0", 800, 600),
    "scribe": ("Scribe (2480×1860)", "&kindle=scribe&w=2480&h=1860&rotate=0", 800, 600),
    "browser": ("800×480", "", 800, 480),
}

_NEW_DASHBOARD_TEMPLATE = {
    "id": "custom_board",
    "title": "Custom Board",
    "button_label": "CUSTOM",
    "version": 2,
    "layout": {
        "type": "vstack",
        "padding_x": 20,
        "padding_y": 8,
        "gap": 10,
        "children": [
            {
                "type": "header",
                "badge": "CUSTOM",
                "title": "{site.name}",
                "subtitle": "{site.region}",
                "height": 60,
            },
            {
                "type": "text_notice",
                "title": "HELLO FOLIOCAST",
                "body": "Edit this JSON to compose metrics, transit, weather, or entity lists.",
                "flex": 1.0,
            },
            {"type": "button_bar", "height": 38},
        ],
    },
}


def _url_query(view: str, present: str, screen: str, use_mock: bool) -> str:
    params: dict[str, str] = {
        "view": view,
        "present": present,
        "screen": screen,
    }
    if use_mock:
        params["mock"] = "1"
    return "/?" + urllib.parse.urlencode(params)


def _json_for_html_script(obj: Any) -> str:
    """Safely serializes JSON for embedding inside a <script type='application/json'> tag."""
    return json.dumps(obj, separators=(",", ":")).replace("<", "\\u003c")


def render_web_ui(
    *,
    version: str,
    site_dict: dict[str, Any],
    feeds_dict: dict[str, Any],
    dashboards: list[dict[str, Any]],
    current_view: str,
    presentation: str,
    use_mock: bool,
    screen: str,
    stopped: bool,
    phase_name: str = "",
    poll_interval: int = 60,
    site_error: str = "",
    feeds_error: str = "",
    schedule_error: str = "",
) -> tuple[bytes, str]:
    """Renders the FolioCast v2 web control plane HTML and strict CSP header.

    Auth parity: sensitive fleet telemetry (/devices), diagnostics (/diag), and
    schedule configuration (/schedule) are NOT embedded in unauthenticated HTML;
    they hydrate client-side once the operator unlocks with X-FolioCast-Token.
    """
    nonce = secrets.token_urlsafe(16)
    csp = (
        f"default-src 'self'; script-src 'nonce-{nonce}'; "
        "style-src 'unsafe-inline'; img-src 'self' data:; "
        "frame-ancestors 'none'; object-src 'none'; base-uri 'none'; form-action 'self'"
    )

    screen_key = screen if screen in _SCREEN_SPECS else "pw5"
    _, screen_img_q, img_w, img_h = _SCREEN_SPECS[screen_key]

    view_q = urllib.parse.quote(current_view, safe="")
    pres_q = urllib.parse.quote(presentation, safe="")
    mock_q = "&mock=1" if use_mock else ""
    img_src = f"/dashboard.png?view={view_q}&present={pres_q}{screen_img_q}{mock_q}"

    auto_href = html.escape(_url_query("auto", presentation, screen_key, use_mock))
    view_links = "".join(
        f'<a class="tab {"active" if d["id"] == current_view else ""}" '
        f"{'aria-current="page" ' if d['id'] == current_view else ''}"
        f'href="{html.escape(_url_query(str(d["id"]), presentation, screen_key, use_mock))}">'
        f"{html.escape(str(d.get('button_label') or d['id']))}</a>"
        for d in dashboards
    )

    pres_links = "".join(
        f'<a class="tab {"active" if p == presentation else ""}" '
        f"{'aria-current="page" ' if p == presentation else ''}"
        f'href="{html.escape(_url_query(current_view, p, screen_key, use_mock))}">'
        f"{label}</a>"
        for p, label in (
            ("interactive", "Interactive"),
            ("idle", "Idle"),
            ("dormant", "Dormant"),
        )
    )

    screen_links = "".join(
        f'<a class="tab {"active" if sk == screen_key else ""}" '
        f"{'aria-current="page" ' if sk == screen_key else ''}"
        f'href="{html.escape(_url_query(current_view, presentation, sk, use_mock))}">'
        f"{html.escape(label)}</a>"
        for sk, (label, _, _, _) in _SCREEN_SPECS.items()
    )

    mock_href = html.escape(
        _url_query(current_view, presentation, screen_key, not use_mock)
    )

    error_banners = "".join(
        f'<div class="alert err" role="alert"><strong>{html.escape(title)} config error:</strong> {html.escape(err)}</div>'
        for title, err in (
            ("Site", site_error),
            ("Feeds", feeds_error),
            ("Schedule", schedule_error),
        )
        if err
    )

    stopped_banner = (
        '<div class="alert warn" role="status" id="stoppedNotice">'
        "<strong>Fleet is currently STOPPED</strong> — <code>/dashboard.png</code> returns HTTP 205 (Reset Content) "
        "so Kindles exit cleanly to Kindle Home. Unlock and click <strong>Resume</strong> to re-enable live rendering."
        "</div>"
        if stopped
        else ""
    )

    feed_options = "".join(
        f'<option value="{html.escape(fid)}">{html.escape(fid)} ({html.escape(str(spec.get("type", "")))})</option>'
        for fid, spec in sorted(feeds_dict.items())
    )

    site_json = html.escape(json.dumps(site_dict, indent=2))
    feeds_json = html.escape(json.dumps({"version": 2, "feeds": feeds_dict}, indent=2))
    dashboards_seed = _json_for_html_script(dashboards)
    template_seed = _json_for_html_script(_NEW_DASHBOARD_TEMPLATE)
    phase_esc = html.escape(phase_name or "unknown")

    doc = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>FolioCast v{html.escape(version)}</title>
<link rel="icon" type="image/svg+xml" href="{FAVICON_DATA_URI}">
<style>
  :root {{
    color-scheme: light;
    --bg: #f4f5f7;
    --surface: #ffffff;
    --ink: #111418;
    --muted: #525864;
    --border: #d0d5dd;
    --accent: #14161a;
    --ok-bg: #ecfdf3;
    --ok-ink: #067647;
    --err-bg: #fef3f2;
    --err-ink: #b42318;
    --warn-bg: #fffaeb;
    --warn-ink: #b54708;
  }}
  * {{ box-sizing: border-box; }}
  body {{ font-family: system-ui, -apple-system, sans-serif; line-height: 1.45; margin: 0; padding: 20px; background: var(--bg); color: var(--ink); }}
  .wrap {{ max-width: 1120px; margin: 0 auto; }}
  header {{ display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 12px; margin-bottom: 16px; }}
  h1 {{ margin: 0; font-size: 1.45rem; display: flex; align-items: center; gap: 8px; }}
  h2 {{ margin: 0 0 10px 0; font-size: 1.05rem; }}
  h3 {{ margin: 14px 0 8px 0; font-size: 0.95rem; color: var(--muted); }}
  .badge {{ background: var(--accent); color: #fff; padding: 3px 9px; border-radius: 6px; font-size: 0.78rem; font-weight: 600; }}
  .pill {{ display: inline-block; padding: 2px 8px; border-radius: 999px; font-size: 0.75rem; font-weight: 600; border: 1px solid var(--border); background: #f9fafb; }}
  .pill.online {{ background: var(--ok-bg); color: var(--ok-ink); border-color: #abefc6; }}
  .pill.offline {{ background: var(--err-bg); color: var(--err-ink); border-color: #fecdca; }}
  .pill.warn {{ background: var(--warn-bg); color: var(--warn-ink); border-color: #fedf89; }}
  .status-meta {{ font-size: 0.9rem; color: var(--muted); }}
  .status-meta strong {{ color: var(--ink); }}
  .nav-groups {{ display: flex; flex-direction: column; gap: 8px; margin-bottom: 14px; }}
  .tabs {{ display: flex; gap: 6px; flex-wrap: wrap; align-items: center; }}
  .tab-label {{ font-size: 0.78rem; font-weight: 700; text-transform: uppercase; letter-spacing: 0.04em; color: var(--muted); margin-inline-end: 4px; }}
  .tab {{ text-decoration: none; color: var(--ink); background: var(--surface); border: 1px solid #475467; padding: 6px 11px; border-radius: 6px; font-weight: 600; font-size: 0.85rem; }}
  .tab.active {{ background: var(--accent); color: #fff; border-color: var(--accent); }}
  .tab:focus-visible, button:focus-visible, input:focus-visible, select:focus-visible, textarea:focus-visible, pre:focus-visible {{
    outline: 3px solid #0b57d0;
    outline-offset: 2px;
  }}
  .card {{ background: var(--surface); border: 1px solid var(--border); border-radius: 10px; padding: 16px; margin-bottom: 16px; }}
  .preview-wrap {{ display: flex; flex-direction: column; gap: 10px; align-items: flex-start; }}
  img.preview {{ width: 100%; max-width: 820px; height: auto; border: 2px solid var(--accent); border-radius: 8px; display: block; background: #fff; }}
  .alert {{ padding: 10px 14px; border-radius: 8px; margin-bottom: 12px; font-size: 0.9rem; border: 1px solid transparent; }}
  .alert.warn {{ background: var(--warn-bg); color: var(--warn-ink); border-color: #fedf89; }}
  .alert.err {{ background: var(--err-bg); color: var(--err-ink); border-color: #fecdca; }}
  .alert.info {{ background: #eff8ff; color: #175cd3; border-color: #b2ddff; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 0.85rem; }}
  .table-scroll {{ overflow-x: auto; }}
  th, td {{ text-align: left; padding: 8px 10px; border-bottom: 1px solid #eaecf0; vertical-align: middle; }}
  th {{ font-size: 0.76rem; text-transform: uppercase; letter-spacing: 0.03em; color: var(--muted); }}
  textarea {{ width: 100%; min-height: 190px; font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 0.82rem; padding: 10px; border: 1px solid #667085; border-radius: 6px; }}
  .row {{ display: flex; gap: 8px; flex-wrap: wrap; align-items: flex-end; margin-top: 10px; }}
  .field {{ display: flex; flex-direction: column; gap: 4px; }}
  .field label {{ font-size: 0.78rem; font-weight: 600; color: var(--muted); }}
  .check-field {{ display: inline-flex; align-items: center; gap: 6px; padding: 8px 4px; font-size: 0.88rem; }}
  button, input, select {{ font: inherit; font-size: 0.88rem; padding: 7px 11px; border-radius: 6px; border: 1px solid #667085; background: #fff; color: var(--ink); min-height: 36px; }}
  button {{ background: var(--accent); color: #fff; border-color: var(--accent); cursor: pointer; font-weight: 600; }}
  button.secondary {{ background: #fff; color: var(--ink); border-color: #667085; }}
  button.danger {{ background: #b42318; color: #fff; border-color: #b42318; }}
  button:disabled {{ opacity: 0.55; cursor: not-allowed; }}
  .msg {{ font-size: 0.88rem; margin-top: 10px; min-height: 1.3em; font-weight: 500; }}
  .msg.ok {{ color: var(--ok-ink); }}
  .msg.err {{ color: var(--err-ink); }}
  .muted {{ color: var(--muted); font-size: 0.85rem; }}
  .grid-2 {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(320px, 1fr)); gap: 16px; }}
  pre.log-box {{ background: #0f172a; color: #e2e8f0; padding: 12px; border-radius: 8px; overflow: auto; max-height: 340px; font-size: 0.78rem; margin: 6px 0 0 0; }}
  dialog {{ border: 1px solid var(--border); border-radius: 12px; padding: 20px; width: min(860px, 94vw); max-height: 88vh; overflow: auto; background: var(--surface); color: var(--ink); box-shadow: 0 20px 50px rgba(0, 0, 0, 0.25); }}
  dialog:modal {{ overscroll-behavior: contain; }}
  dialog::backdrop {{ background: rgba(15, 23, 42, 0.55); overflow: hidden; overscroll-behavior: contain; }}
  .dialog-head {{ display: flex; justify-content: space-between; align-items: center; gap: 12px; margin-bottom: 12px; }}
  .dialog-head h1 {{ font-size: 1.15rem; margin: 0; }}
  .transitions {{ display: flex; gap: 8px; flex-wrap: wrap; list-style: none; padding: 0; margin: 6px 0 0 0; }}
  .transitions li {{ background: #f2f4f7; border: 1px solid var(--border); border-radius: 6px; padding: 4px 9px; font-size: 0.8rem; }}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <h1>FolioCast <span class="badge">v{html.escape(version)}</span></h1>
    <div class="status-meta">
      Phase: <strong id="hdrPhase">{phase_esc}</strong> (<span id="hdrPoll">{int(poll_interval)}</span>s)
      · Fleet: <strong id="hdrStatus">{"STOPPED" if stopped else "ACTIVE"}</strong>
    </div>
  </header>

  {error_banners}
  {stopped_banner}

  <nav class="nav-groups" aria-label="Dashboard preview controls">
    <div class="tabs">
      <span class="tab-label">View</span>
      <a class="tab {"active" if current_view == "auto" else ""}" {'aria-current="page" ' if current_view == "auto" else ""}href="{auto_href}">AUTO</a>
      {view_links}
    </div>
    <div class="tabs">
      <span class="tab-label">Mode</span>
      {pres_links}
      <span class="tab-label" style="margin-inline-start:8px;">Screen</span>
      {screen_links}
      <a class="tab {"active" if use_mock else ""}" style="margin-inline-start:8px;" href="{mock_href}">{"Mock Preview (On)" if use_mock else "Mock Preview"}</a>
    </div>
  </nav>

  <main>
    <section class="card" aria-labelledby="previewHeading">
      <div class="row" style="justify-content:space-between; margin-top:0; margin-bottom:10px;">
        <h2 id="previewHeading" style="margin:0;">Live Preview</h2>
        <button type="button" class="secondary" id="refreshPreviewBtn">Refresh Preview</button>
      </div>
      <div class="preview-wrap">
        <img id="previewImg" class="preview" src="{img_src}" width="{img_w}" height="{img_h}" fetchpriority="high" alt="FolioCast Dashboard Preview">
      </div>
    </section>

    <section class="card" aria-labelledby="fleetHeading">
      <h2 id="fleetHeading">Control Plane Auth &amp; Fleet</h2>
      <form id="authForm" class="row" action="#" method="POST">
        <div class="field">
          <label for="tok">Control Token (<code>X-FolioCast-Token</code>)</label>
          <input id="tok" name="token" type="password" autocomplete="current-password" placeholder="Paste FOLIOCAST_CONTROL_TOKEN">
        </div>
        <button type="submit">Unlock &amp; Sync</button>
        <button type="button" class="secondary" id="clearTokBtn">Lock</button>
        <button type="button" class="secondary" id="refreshFleetBtn">Refresh Fleet</button>
      </form>
      <div id="authBanner" class="alert info" style="margin-top:10px; margin-bottom:0;">
        Enter your <code>X-FolioCast-Token</code> to load fleet devices, diagnostics, logs, and schedule controls.
      </div>

      <div class="row">
        <div class="field">
          <label for="targetDev">Target Device</label>
          <select id="targetDev" name="client_id">
            <option value="all">All Devices (all)</option>
          </select>
        </div>
        <button type="button" id="stopBtn" class="danger">Stop</button>
        <button type="button" id="resumeBtn">Resume</button>

        <div class="field">
          <label for="modeSel">Run Mode</label>
          <select id="modeSel" name="mode">
            <option value="sleep-suspend">sleep-suspend</option>
            <option value="sleep">sleep</option>
            <option value="resident">resident</option>
            <option value="oneshot">oneshot</option>
          </select>
        </div>
        <button type="button" class="secondary" id="applyModeBtn">Set Mode</button>

        <div class="field">
          <label for="actionSel">Lifecycle Action</label>
          <select id="actionSel" name="action">
            <option value="restart">restart</option>
            <option value="update">update</option>
            <option value="reboot">reboot</option>
            <option value="clear_backup">clear_backup</option>
          </select>
        </div>
        <button type="button" class="secondary" id="sendActionBtn">Run Action</button>

        <div class="field">
          <label for="diagSel">Diagnostics / Probe</label>
          <select id="diagSel" name="diag">
            <option value="diag:quick">Diag: quick</option>
            <option value="diag:full">Diag: full</option>
            <option value="probe:probe-frontlight">Probe: frontlight</option>
            <option value="probe:probe-touch">Probe: touch</option>
            <option value="probe:probe-touch-raw">Probe: touch-raw</option>
            <option value="probe:probe-rtc">Probe: rtc</option>
            <option value="probe:probe-lipc">Probe: lipc</option>
            <option value="probe:probe-power">Probe: power</option>
            <option value="probe:probe-net">Probe: net</option>
            <option value="probe:probe-procs">Probe: procs</option>
            <option value="probe:probe-display">Probe: display</option>
            <option value="probe:disable-ads">Action: disable-ads</option>
          </select>
        </div>
        <button type="button" class="secondary" id="sendDiagBtn">Queue</button>
      </div>
      <div class="ctrl-row" style="margin-top:8px;">
        <div class="field">
          <label for="customProbeKind">Read-Only Inspector</label>
          <select id="customProbeKind" name="custom_probe_kind">
            <option value="sysfs">sysfs / proc path</option>
            <option value="lipc-get">lipc-get (target:prop)</option>
          </select>
        </div>
        <div class="field" style="flex:1; min-width:220px;">
          <label for="customProbeArg">Path or Target:Prop</label>
          <input id="customProbeArg" type="text" placeholder="/sys/class/power_supply" autocomplete="off" spellcheck="false" />
        </div>
        <button type="button" class="secondary" id="sendCustomProbeBtn">Queue Probe</button>
      </div>
      <div id="ctrlMsg" class="msg" aria-live="polite"></div>

      <div class="table-scroll" style="margin-top:12px;">
        <table>
          <thead>
            <tr>
              <th>Client ID</th>
              <th>Status</th>
              <th>Version / FW</th>
              <th>Mode / Pending</th>
              <th>Battery</th>
              <th>Panel</th>
              <th>Last Seen</th>
              <th>IP</th>
              <th>Inspect</th>
            </tr>
          </thead>
          <tbody id="fleetBody">
            <tr><td colspan="9" class="muted">Locked — unlock with control token to view fleet devices.</td></tr>
          </tbody>
        </table>
      </div>
    </section>

    <div class="grid-2">
      <section class="card" aria-labelledby="siteHeading">
        <h2 id="siteHeading">Site Configuration (<code>/api/site</code>)</h2>
        <div class="field">
          <label for="siteJson">site.json</label>
          <textarea id="siteJson" name="site_json" spellcheck="false">{site_json}</textarea>
        </div>
        <div class="row">
          <button type="button" id="saveSiteBtn">Save Site</button>
          <button type="button" class="secondary" id="resetSiteBtn">Reset Defaults</button>
        </div>
        <div id="siteMsg" class="msg" aria-live="polite"></div>
      </section>

      <section class="card" aria-labelledby="feedsHeading">
        <h2 id="feedsHeading">Feeds Configuration (<code>/api/feeds</code>)</h2>
        <div class="row" style="margin-top:0; margin-bottom:8px;">
          <div class="field">
            <label for="testFeedSel">Test Feed Observation</label>
            <select id="testFeedSel" name="test_feed">{feed_options}</select>
          </div>
          <button type="button" class="secondary" id="testFeedLiveBtn">Test Live</button>
          <button type="button" class="secondary" id="testFeedMockBtn">Test Mock</button>
        </div>
        <div class="field">
          <label for="feedsJson">feeds.json (redacted secrets are preserved on save)</label>
          <textarea id="feedsJson" name="feeds_json" spellcheck="false">{feeds_json}</textarea>
        </div>
        <div class="row">
          <button type="button" id="saveFeedsBtn">Save Feeds</button>
        </div>
        <div id="feedsMsg" class="msg" aria-live="polite"></div>
      </section>
    </div>

    <section class="card" aria-labelledby="schedHeading">
      <h2 id="schedHeading">Schedule &amp; Runtime Overrides (<code>/schedule</code>)</h2>
      <div class="row">
        <div class="field">
          <label for="forcePhaseSel">Force Phase</label>
          <select id="forcePhaseSel" name="force_phase">
            <option value="auto">auto (schedule)</option>
            <option value="peak">peak</option>
            <option value="offpeak">offpeak</option>
            <option value="overnight">overnight</option>
          </select>
        </div>
        <label class="check-field" for="forceFastChk">
          <input type="checkbox" id="forceFastChk" name="force_fast_poll">
          Force 60s interactive poll
        </label>
        <button type="button" id="applyOverrideBtn">Apply Override</button>
        <button type="button" class="secondary" id="clearOverrideBtn">Clear Override</button>
        <button type="button" class="secondary" id="resetSchedBtn">Reset Schedule</button>
      </div>
      <div id="schedUpcomingWrap" style="margin-top:10px;">
        <h3>Upcoming 24h Transitions</h3>
        <ul id="schedUpcoming" class="transitions"><li class="muted">Unlock to load schedule state.</li></ul>
      </div>
      <div class="field" style="margin-top:12px;">
        <label for="schedJson">schedule.json</label>
        <textarea id="schedJson" name="schedule_json" spellcheck="false" placeholder="Unlock with control token to load schedule.json"></textarea>
      </div>
      <div class="row">
        <button type="button" id="saveSchedBtn">Save Schedule</button>
      </div>
      <div id="schedMsg" class="msg" aria-live="polite"></div>
    </section>

    <section class="card" aria-labelledby="dashHeading">
      <h2 id="dashHeading">Dashboards (<code>/dashboards</code>)</h2>
      <div class="table-scroll">
        <table>
          <thead><tr><th>ID</th><th>Title</th><th>Button</th><th>Type</th><th>Feeds</th><th>Actions</th></tr></thead>
          <tbody id="dashBody"></tbody>
        </table>
      </div>
      <div class="field" style="margin-top:12px;">
        <label for="dashJson">Dashboard DSL JSON</label>
        <textarea id="dashJson" name="dashboard_json" spellcheck="false"></textarea>
      </div>
      <div class="row">
        <button type="button" id="saveDashBtn">Save Dashboard</button>
        <button type="button" class="secondary" id="newDashBtn">New Template</button>
      </div>
      <div id="dashMsg" class="msg" aria-live="polite"></div>
    </section>
  </main>
</div>

<dialog id="diagDialog" closedby="any" aria-labelledby="diagDialogTitle">
  <div class="dialog-head">
    <h1 id="diagDialogTitle">Device Diagnostics &amp; Logs</h1>
    <form method="dialog"><button type="submit" class="secondary" autofocus>Close</button></form>
  </div>
  <h3>Recent Logs</h3>
  <pre id="diagLogsPre" class="log-box" role="region" aria-label="Recent device logs" tabindex="0"><code>No logs recorded.</code></pre>
  <h3>Latest Diagnostics Snapshot</h3>
  <pre id="diagTextPre" class="log-box" role="region" aria-label="Device diagnostics snapshot" tabindex="0"><code>Loading…</code></pre>
</dialog>

<dialog id="feedTestDialog" closedby="any" aria-labelledby="feedTestTitle">
  <div class="dialog-head">
    <h1 id="feedTestTitle">Feed Observation</h1>
    <form method="dialog"><button type="submit" class="secondary" autofocus>Close</button></form>
  </div>
  <div id="feedTestMeta" class="muted" style="margin-bottom:8px;"></div>
  <pre id="feedTestPre" class="log-box" role="region" aria-label="Feed observation JSON" tabindex="0"><code>Loading…</code></pre>
</dialog>

<script id="seedDashboards" type="application/json">{dashboards_seed}</script>
<script id="seedTemplate" type="application/json">{template_seed}</script>
<script nonce="{nonce}">
(() => {{
  const tokInput = document.getElementById("tok");
  const authBanner = document.getElementById("authBanner");
  const fleetBody = document.getElementById("fleetBody");
  const targetDev = document.getElementById("targetDev");
  const previewImg = document.getElementById("previewImg");
  const basePreviewSrc = previewImg.getAttribute("src");
  const diagDialog = document.getElementById("diagDialog");
  const feedTestDialog = document.getElementById("feedTestDialog");
  let devicesCache = [];
  let dashboardsCache = JSON.parse(document.getElementById("seedDashboards").textContent || "[]");
  const newTemplate = JSON.parse(document.getElementById("seedTemplate").textContent || "{{}}");

  // Light-dismiss fallback for browsers without native <dialog closedby="any">
  if (!("closedBy" in HTMLDialogElement.prototype)) {{
    const outside = (e, dlg) => {{
      const r = dlg.getBoundingClientRect();
      return e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom;
    }};
    for (const dlg of document.querySelectorAll('dialog[closedby="any"]')) {{
      let downOut = false;
      dlg.addEventListener("pointerdown", (e) => {{ downOut = outside(e, dlg); }});
      dlg.addEventListener("pointerup", (e) => {{ if (downOut && outside(e, dlg)) dlg.close(); }});
    }}
  }}

  const getToken = () => (localStorage.getItem("foliocast_token") || "").trim();
  const authHeaders = (jsonBody) => {{
    const h = {{ "X-FolioCast-Token": getToken() }};
    if (jsonBody) h["Content-Type"] = "application/json";
    return h;
  }};

  function setMsg(el, ok, text) {{
    el.className = "msg " + (ok ? "ok" : "err");
    el.textContent = (ok ? "✓ " : "✕ ") + text;
  }}

  function refreshPreview() {{
    const sep = basePreviewSrc.includes("?") ? "&" : "?";
    previewImg.src = basePreviewSrc + sep + "t=" + Date.now();
  }}

  async function apiRequest(method, url, bodyObj, msgEl) {{
    try {{
      const opts = {{ method, headers: authHeaders(bodyObj !== undefined) }};
      if (bodyObj !== undefined) opts.body = JSON.stringify(bodyObj);
      const res = await fetch(url, opts);
      const raw = await res.text();
      let parsed = null;
      try {{ parsed = raw ? JSON.parse(raw) : null; }} catch (_e) {{}}
      if (!res.ok) {{
        const detail = (parsed && parsed.error) ? parsed.error : ("HTTP " + res.status);
        if (msgEl) setMsg(msgEl, false, detail);
        return {{ ok: false, status: res.status, data: parsed }};
      }}
      if (msgEl) setMsg(msgEl, true, "Saved (" + res.status + ")");
      return {{ ok: true, status: res.status, data: parsed }};
    }} catch (err) {{
      if (msgEl) setMsg(msgEl, false, err.message || "Network error");
      return {{ ok: false, status: 0, data: null }};
    }}
  }}

  function parseJsonArea(areaId, msgEl) {{
    const el = document.getElementById(areaId);
    try {{
      const val = JSON.parse(el.value);
      el.removeAttribute("aria-invalid");
      return val;
    }} catch (err) {{
      el.setAttribute("aria-invalid", "true");
      setMsg(msgEl, false, "Invalid JSON: " + err.message);
      el.focus();
      return null;
    }}
  }}

  function relAge(ts) {{
    if (!ts) return "never";
    const diff = Math.max(0, Math.round(Date.now() / 1000 - ts));
    if (diff < 60) return diff + "s ago";
    if (diff < 3600) return Math.round(diff / 60) + "m ago";
    return Math.round(diff / 3600) + "h ago";
  }}

  function el(tag, attrs, text) {{
    const node = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs || {{}})) node.setAttribute(k, v);
    if (text !== undefined) node.textContent = text;
    return node;
  }}

  function renderFleet(devices) {{
    devicesCache = devices || [];
    const prevTarget = targetDev.value || "all";
    targetDev.replaceChildren(el("option", {{ value: "all" }}, "All Devices (all)"));
    for (const d of devicesCache) {{
      targetDev.appendChild(el("option", {{ value: d.client_id }}, d.client_id + " (" + d.status + ")"));
    }}
    if ([...targetDev.options].some(o => o.value === prevTarget)) targetDev.value = prevTarget;

    fleetBody.replaceChildren();
    if (!devicesCache.length) {{
      const tr = el("tr");
      tr.appendChild(el("td", {{ colspan: "9", class: "muted" }}, "No Kindle devices registered yet."));
      fleetBody.appendChild(tr);
      return;
    }}
    for (const d of devicesCache) {{
      const tr = el("tr");
      tr.appendChild(el("td", {{}}, d.client_id));

      const tdStatus = el("td");
      tdStatus.appendChild(el("span", {{ class: "pill " + (d.online ? "online" : "offline") }}, d.online ? "online" : "offline"));
      if (d.stopped) {{
        tdStatus.appendChild(document.createTextNode(" "));
        tdStatus.appendChild(el("span", {{ class: "pill warn" }}, "stopped"));
      }}
      tr.appendChild(tdStatus);

      const ver = (d.client_version || "-") + (d.firmware_version ? " / " + d.firmware_version : "");
      tr.appendChild(el("td", {{}}, ver));

      const pend = [
        d.target_mode && d.target_mode !== d.client_mode ? "→" + d.target_mode : "",
        d.pending_action ? "act:" + d.pending_action : "",
        d.pending_diag ? "diag:" + d.pending_diag : ""
      ].filter(Boolean).join(" ");
      tr.appendChild(el("td", {{}}, (d.client_mode || "-") + (pend ? " (" + pend + ")" : "")));

      const batt = d.battery !== null && d.battery !== undefined
        ? Math.round(d.battery) + "%" + (d.charging ? " ⚡" : "")
        : "-";
      tr.appendChild(el("td", {{}}, batt));

      const panel = (d.panel_width && d.panel_height) ? (d.panel_width + "×" + d.panel_height) : "-";
      tr.appendChild(el("td", {{}}, panel));
      tr.appendChild(el("td", {{}}, relAge(d.last_seen)));
      tr.appendChild(el("td", {{}}, d.remote_ip || "-"));

      const tdAct = el("td");
      const btn = el("button", {{ type: "button", class: "secondary" }}, "Logs & Diag");
      btn.addEventListener("click", () => openDiagModal(d));
      tdAct.appendChild(btn);
      tr.appendChild(tdAct);
      fleetBody.appendChild(tr);
    }}
  }}

  async function openDiagModal(dev) {{
    document.getElementById("diagDialogTitle").textContent = "Diagnostics & Logs — " + dev.client_id;
    const logs = (dev.recent_logs && dev.recent_logs.length) ? dev.recent_logs.join("\\n") : "No recent logs in ring buffer.";
    document.querySelector("#diagLogsPre code").textContent = logs;
    const diagCode = document.querySelector("#diagTextPre code");
    diagCode.textContent = "Loading…";
    diagDialog.showModal();
    try {{
      const res = await fetch("/diag?client_id=" + encodeURIComponent(dev.client_id), {{ headers: authHeaders(false) }});
      if (res.status === 404) {{
        diagCode.textContent = "No diagnostics uploaded yet for this device.";
      }} else if (!res.ok) {{
        diagCode.textContent = "Error fetching diagnostics (HTTP " + res.status + ").";
      }} else {{
        diagCode.textContent = await res.text();
      }}
    }} catch (err) {{
      diagCode.textContent = "Failed to load diagnostics: " + err.message;
    }}
  }}

  function renderSchedule(report) {{
    if (!report) return;
    if (report.current) {{
      document.getElementById("hdrPhase").textContent = report.current.phase || "unknown";
      document.getElementById("hdrPoll").textContent = String(report.current.poll_interval || 60);
    }}
    const sel = document.getElementById("forcePhaseSel");
    const phases = Object.keys((report.config && report.config.phases) || {{}});
    sel.replaceChildren(el("option", {{ value: "auto" }}, "auto (schedule)"));
    for (const p of phases) sel.appendChild(el("option", {{ value: p }}, p));
    const ov = report.overrides || {{}};
    sel.value = ov.force_phase || "auto";
    document.getElementById("forceFastChk").checked = Boolean(ov.force_fast_poll);

    const ul = document.getElementById("schedUpcoming");
    ul.replaceChildren();
    const upcoming = report.upcoming || [];
    if (!upcoming.length) {{
      ul.appendChild(el("li", {{ class: "muted" }}, "No phase transitions scheduled in next 24h."));
    }} else {{
      for (const u of upcoming) {{
        ul.appendChild(el("li", {{}}, (u.at || "").replace("T", " ") + " → " + u.phase));
      }}
    }}
    document.getElementById("schedJson").value = JSON.stringify(report.config || {{}}, null, 2);
  }}

  function renderDashboards(list) {{
    dashboardsCache = list || [];
    const tbody = document.getElementById("dashBody");
    tbody.replaceChildren();
    for (const d of dashboardsCache) {{
      const tr = el("tr");
      tr.appendChild(el("td", {{}}, d.id));
      tr.appendChild(el("td", {{}}, d.title || ""));
      tr.appendChild(el("td", {{}}, d.button_label || ""));
      tr.appendChild(el("td", {{}}, d.is_builtin ? "Built-in" : "Custom"));
      tr.appendChild(el("td", {{}}, (d.feeds || []).join(", ") || "-"));
      const tdAct = el("td");
      const loadBtn = el("button", {{ type: "button", class: "secondary" }}, "Edit");
      loadBtn.addEventListener("click", () => {{
        document.getElementById("dashJson").value = JSON.stringify({{
          id: d.id, title: d.title, button_label: d.button_label,
          description: d.description || "", version: d.version || 2,
          layout: d.layout
        }}, null, 2);
      }});
      tdAct.appendChild(loadBtn);
      if (!d.is_builtin) {{
        tdAct.appendChild(document.createTextNode(" "));
        const delBtn = el("button", {{ type: "button", class: "danger" }}, "Delete");
        delBtn.addEventListener("click", async () => {{
          const msg = document.getElementById("dashMsg");
          const r = await apiRequest("DELETE", "/dashboards/" + encodeURIComponent(d.id), undefined, msg);
          if (r.ok && r.data && r.data.dashboards) {{
            renderDashboards(r.data.dashboards);
            setMsg(msg, true, "Deleted dashboard " + d.id);
          }}
        }});
        tdAct.appendChild(delBtn);
      }}
      tr.appendChild(tdAct);
      tbody.appendChild(tr);
    }}
  }}

  async function syncControlPlane(showMsg) {{
    const msgEl = document.getElementById("ctrlMsg");
    if (!getToken()) {{
      authBanner.className = "alert info";
      authBanner.textContent = "Locked — enter X-FolioCast-Token above to load fleet devices, diagnostics, and schedule controls.";
      fleetBody.replaceChildren();
      const tr = el("tr");
      tr.appendChild(el("td", {{ colspan: "9", class: "muted" }}, "Locked — unlock with control token to view fleet devices."));
      fleetBody.appendChild(tr);
      return;
    }}
    const [devRes, schedRes] = await Promise.all([
      apiRequest("GET", "/devices", undefined, null),
      apiRequest("GET", "/schedule", undefined, null),
    ]);
    if (!devRes.ok || !schedRes.ok) {{
      authBanner.className = "alert err";
      authBanner.textContent = "Authentication failed (HTTP " + (devRes.status || schedRes.status) + "). Verify X-FolioCast-Token.";
      if (showMsg) setMsg(msgEl, false, "Invalid control token");
      return;
    }}
    authBanner.className = "alert info";
    authBanner.textContent = "Control plane unlocked — targeting " + (devRes.data.devices || []).length + " registered device(s).";
    renderFleet(devRes.data.devices || []);
    renderSchedule(schedRes.data);
    if (showMsg) setMsg(msgEl, true, "Control plane synced");
  }}

  async function testFeed(isMock) {{
    const fid = document.getElementById("testFeedSel").value;
    if (!fid) return;
    document.getElementById("feedTestTitle").textContent = "Feed: " + fid + (isMock ? " (Mock)" : " (Live)");
    const meta = document.getElementById("feedTestMeta");
    const code = document.querySelector("#feedTestPre code");
    meta.textContent = "Fetching…";
    code.textContent = "";
    feedTestDialog.showModal();
    try {{
      const res = await fetch("/api/feeds/" + encodeURIComponent(fid) + (isMock ? "?mock=1" : ""));
      const data = await res.json();
      const obs = data.observation || {{}};
      meta.textContent = "Status: " + (obs.status || "?") + " · Live: " + Boolean(obs.is_live) + (obs.error ? " · Error: " + obs.error : "");
      code.textContent = JSON.stringify(obs, null, 2);
    }} catch (err) {{
      meta.textContent = "Fetch failed: " + err.message;
    }}
  }}

  document.getElementById("refreshPreviewBtn").addEventListener("click", refreshPreview);

  document.getElementById("authForm").addEventListener("submit", (e) => {{
    e.preventDefault();
    localStorage.setItem("foliocast_token", tokInput.value.trim());
    syncControlPlane(true);
  }});
  document.getElementById("clearTokBtn").addEventListener("click", () => {{
    localStorage.removeItem("foliocast_token");
    tokInput.value = "";
    syncControlPlane(false);
    setMsg(document.getElementById("ctrlMsg"), true, "Token cleared");
  }});
  document.getElementById("refreshFleetBtn").addEventListener("click", () => syncControlPlane(true));

  document.getElementById("stopBtn").addEventListener("click", async () => {{
    const r = await apiRequest("POST", "/stop", {{ client_id: targetDev.value }}, document.getElementById("ctrlMsg"));
    if (r.ok) {{
      if (targetDev.value === "all") document.getElementById("hdrStatus").textContent = "STOPPED";
      syncControlPlane(false);
    }}
  }});
  document.getElementById("resumeBtn").addEventListener("click", async () => {{
    const r = await apiRequest("POST", "/resume", {{ client_id: targetDev.value }}, document.getElementById("ctrlMsg"));
    if (r.ok) {{
      if (targetDev.value === "all") document.getElementById("hdrStatus").textContent = "ACTIVE";
      const notice = document.getElementById("stoppedNotice");
      if (notice && targetDev.value === "all") notice.remove();
      syncControlPlane(false);
      refreshPreview();
    }}
  }});
  document.getElementById("applyModeBtn").addEventListener("click", async () => {{
    const r = await apiRequest("POST", "/mode", {{
      client_id: targetDev.value, mode: document.getElementById("modeSel").value
    }}, document.getElementById("ctrlMsg"));
    if (r.ok) syncControlPlane(false);
  }});
  document.getElementById("sendActionBtn").addEventListener("click", async () => {{
    const r = await apiRequest("POST", "/action", {{
      client_id: targetDev.value, action: document.getElementById("actionSel").value
    }}, document.getElementById("ctrlMsg"));
    if (r.ok) syncControlPlane(false);
  }});
  document.getElementById("sendDiagBtn").addEventListener("click", async () => {{
    const raw = document.getElementById("diagSel").value;
    const [kind, val] = raw.split(":", 2);
    const url = kind === "probe" ? "/diag/probe" : "/diag/request";
    const payload = kind === "probe"
      ? {{ client_id: targetDev.value, probe: val }}
      : {{ client_id: targetDev.value, level: val }};
    const r = await apiRequest("POST", url, payload, document.getElementById("ctrlMsg"));
    if (r.ok) syncControlPlane(false);
  }});
  const customProbeKind = document.getElementById("customProbeKind");
  const customProbeArg = document.getElementById("customProbeArg");
  customProbeKind.addEventListener("change", () => {{
    customProbeArg.placeholder = customProbeKind.value === "lipc-get"
      ? "com.lab126.powerd:battLevel"
      : "/sys/class/power_supply";
  }});
  document.getElementById("sendCustomProbeBtn").addEventListener("click", async () => {{
    const arg = (customProbeArg.value || "").trim();
    const msg = document.getElementById("ctrlMsg");
    if (!arg) {{ setMsg(msg, "Enter a /sys or /proc path or target:prop.", "err"); return; }}
    const r = await apiRequest("POST", "/diag/probe", {{
      client_id: targetDev.value,
      probe: `${{customProbeKind.value}}:${{arg}}`
    }}, msg);
    if (r.ok) syncControlPlane(false);
  }});

  document.getElementById("saveSiteBtn").addEventListener("click", async () => {{
    const msg = document.getElementById("siteMsg");
    const parsed = parseJsonArea("siteJson", msg);
    if (!parsed) return;
    const r = await apiRequest("POST", "/api/site", parsed, msg);
    if (r.ok && r.data && r.data.site) {{
      document.getElementById("siteJson").value = JSON.stringify(r.data.site, null, 2);
      refreshPreview();
    }}
  }});
  document.getElementById("resetSiteBtn").addEventListener("click", async () => {{
    const msg = document.getElementById("siteMsg");
    const r = await apiRequest("POST", "/api/site", {{ action: "reset" }}, msg);
    if (r.ok && r.data && r.data.site) {{
      document.getElementById("siteJson").value = JSON.stringify(r.data.site, null, 2);
      refreshPreview();
    }}
  }});

  document.getElementById("testFeedLiveBtn").addEventListener("click", () => testFeed(false));
  document.getElementById("testFeedMockBtn").addEventListener("click", () => testFeed(true));
  document.getElementById("saveFeedsBtn").addEventListener("click", async () => {{
    const msg = document.getElementById("feedsMsg");
    const parsed = parseJsonArea("feedsJson", msg);
    if (!parsed) return;
    const r = await apiRequest("POST", "/api/feeds", parsed, msg);
    if (r.ok && r.data && r.data.feeds) {{
      document.getElementById("feedsJson").value = JSON.stringify({{ version: 2, feeds: r.data.feeds }}, null, 2);
      const sel = document.getElementById("testFeedSel");
      sel.replaceChildren();
      for (const [fid, spec] of Object.entries(r.data.feeds).sort()) {{
        sel.appendChild(el("option", {{ value: fid }}, fid + " (" + (spec.type || "") + ")"));
      }}
      refreshPreview();
    }}
  }});

  document.getElementById("applyOverrideBtn").addEventListener("click", async () => {{
    const msg = document.getElementById("schedMsg");
    const r = await apiRequest("POST", "/schedule", {{
      action: "override",
      force_phase: document.getElementById("forcePhaseSel").value,
      force_fast_poll: document.getElementById("forceFastChk").checked
    }}, msg);
    if (r.ok) {{ renderSchedule(r.data); refreshPreview(); }}
  }});
  document.getElementById("clearOverrideBtn").addEventListener("click", async () => {{
    const msg = document.getElementById("schedMsg");
    const r = await apiRequest("POST", "/schedule", {{ action: "clear_override" }}, msg);
    if (r.ok) {{ renderSchedule(r.data); refreshPreview(); }}
  }});
  document.getElementById("resetSchedBtn").addEventListener("click", async () => {{
    const msg = document.getElementById("schedMsg");
    const r = await apiRequest("POST", "/schedule", {{ action: "reset" }}, msg);
    if (r.ok) {{ renderSchedule(r.data); refreshPreview(); }}
  }});
  document.getElementById("saveSchedBtn").addEventListener("click", async () => {{
    const msg = document.getElementById("schedMsg");
    const parsed = parseJsonArea("schedJson", msg);
    if (!parsed) return;
    const r = await apiRequest("POST", "/schedule", {{ action: "save", config: parsed }}, msg);
    if (r.ok) {{ renderSchedule(r.data); refreshPreview(); }}
  }});

  document.getElementById("newDashBtn").addEventListener("click", () => {{
    document.getElementById("dashJson").value = JSON.stringify(newTemplate, null, 2);
  }});
  document.getElementById("saveDashBtn").addEventListener("click", async () => {{
    const msg = document.getElementById("dashMsg");
    const parsed = parseJsonArea("dashJson", msg);
    if (!parsed) return;
    const did = String(parsed.id || "").trim().toLowerCase();
    const url = did ? ("/dashboards/" + encodeURIComponent(did)) : "/dashboards";
    const r = await apiRequest("POST", url, parsed, msg);
    if (r.ok) {{
      const listRes = await apiRequest("GET", "/dashboards", undefined, null);
      if (listRes.ok && listRes.data && listRes.data.dashboards) renderDashboards(listRes.data.dashboards);
      refreshPreview();
    }}
  }});

  // Initial hydrate
  document.getElementById("dashJson").value = JSON.stringify(newTemplate, null, 2);
  renderDashboards(dashboardsCache);
  tokInput.value = getToken();
  if (getToken()) syncControlPlane(false);
}})();
</script>
</body>
</html>"""
    return doc.encode("utf-8"), csp
