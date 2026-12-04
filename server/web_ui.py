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


def render_web_ui(
    *,
    version: str,
    site_dict: dict[str, Any],
    feeds_dict: dict[str, Any],
    schedule_report: dict[str, Any],
    dashboards: list[dict[str, Any]],
    devices: list[dict[str, Any]],
    current_view: str,
    presentation: str,
    use_mock: bool,
    screen: str,
    stopped: bool,
) -> tuple[bytes, str]:
    """Renders the FolioCast v2 web UI HTML and its Content-Security-Policy header."""
    nonce = secrets.token_urlsafe(16)
    csp = (
        f"default-src 'self'; script-src 'nonce-{nonce}'; "
        "style-src 'unsafe-inline'; img-src 'self' data:;"
    )

    view_esc = html.escape(current_view)
    pres_esc = html.escape(presentation)
    screen_esc = html.escape(screen)
    mock_q = "&mock=1" if use_mock else ""
    img_src = f"/dashboard.png?view={view_esc}&present={pres_esc}&kindle={screen_esc}&rotate=0{mock_q}"

    view_links = "".join(
        f'<a class="tab {"active" if d["id"] == current_view else ""}" '
        f'href="/?view={html.escape(d["id"])}&present={pres_esc}&screen={screen_esc}{mock_q}">'
        f"{html.escape(d['button_label'])}</a>"
        for d in dashboards
    )

    dev_rows = (
        "".join(
            f"<tr><td>{html.escape(d['client_id'])}</td>"
            f"<td>{html.escape(d['status'])}</td>"
            f"<td>{html.escape(d.get('client_version') or '-')}</td>"
            f"<td>{html.escape(d.get('client_mode') or '-')}</td>"
            f"<td>{d['battery'] if d['battery'] is not None else '-'}%</td>"
            f"<td>{html.escape(d.get('remote_ip') or '-')}</td></tr>"
            for d in devices
        )
        or '<tr><td colspan="6">No devices registered yet.</td></tr>'
    )

    site_json = html.escape(json.dumps(site_dict, indent=2))
    feeds_json = html.escape(json.dumps({"version": 2, "feeds": feeds_dict}, indent=2))
    sched_json = html.escape(json.dumps(schedule_report.get("config", {}), indent=2))
    phase_name = html.escape(str(schedule_report.get("current", {}).get("phase", "")))
    poll_sec = int(schedule_report.get("current", {}).get("poll_interval", 60))

    doc = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>FolioCast v{html.escape(version)}</title>
<link rel="icon" type="image/svg+xml" href="{FAVICON_DATA_URI}">
<style>
  body {{ font-family: system-ui, -apple-system, sans-serif; margin: 0; padding: 20px; background: #f6f7f8; color: #111; }}
  .wrap {{ max-width: 1080px; margin: 0 auto; }}
  header {{ display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 12px; margin-bottom: 16px; }}
  h1 {{ margin: 0; font-size: 22px; }}
  .badge {{ background: #111; color: #fff; padding: 4px 10px; border-radius: 6px; font-size: 12px; font-weight: 600; }}
  .tabs {{ display: flex; gap: 8px; flex-wrap: wrap; margin-bottom: 14px; }}
  .tab {{ text-decoration: none; color: #111; background: #fff; border: 1px solid #222; padding: 6px 12px; border-radius: 6px; font-weight: 600; font-size: 13px; }}
  .tab.active {{ background: #111; color: #fff; }}
  .card {{ background: #fff; border: 1px solid #d4d7dc; border-radius: 10px; padding: 16px; margin-bottom: 16px; }}
  img.preview {{ width: 100%; max-width: 820px; border: 2px solid #111; border-radius: 8px; display: block; background: #fff; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 13px; }}
  th, td {{ text-align: left; padding: 8px; border-bottom: 1px solid #e4e6ea; }}
  textarea {{ width: 100%; min-height: 180px; font-family: ui-monospace, monospace; font-size: 12px; box-sizing: border-box; }}
  .row {{ display: flex; gap: 8px; flex-wrap: wrap; align-items: center; margin-top: 8px; }}
  button, input, select {{ padding: 6px 10px; border-radius: 6px; border: 1px solid #999; font-size: 13px; }}
  button {{ background: #111; color: #fff; border-color: #111; cursor: pointer; }}
  .msg {{ font-size: 13px; margin-top: 8px; color: #0a5; }}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <h1>FolioCast <span class="badge">v{html.escape(version)}</span></h1>
    <div>Phase: <strong>{phase_name}</strong> ({poll_sec}s) · Status: <strong>{"STOPPED" if stopped else "ACTIVE"}</strong></div>
  </header>

  <div class="tabs">
    <a class="tab {"active" if current_view == "auto" else ""}" href="/?view=auto&present={pres_esc}&screen={screen_esc}{mock_q}">AUTO</a>
    {view_links}
    <a class="tab" href="/?view={view_esc}&present=interactive&screen={screen_esc}{mock_q}">Interactive</a>
    <a class="tab" href="/?view={view_esc}&present=idle&screen={screen_esc}{mock_q}">Idle</a>
    <a class="tab" href="/?view={view_esc}&present=dormant&screen={screen_esc}{mock_q}">Dormant</a>
    <a class="tab" href="/?view={view_esc}&present={pres_esc}&screen={screen_esc}{"" if use_mock else "&mock=1"}">{"Live Data" if use_mock else "Mock Preview"}</a>
  </div>

  <div class="card">
    <img class="preview" src="{img_src}" alt="FolioCast Dashboard Preview">
  </div>

  <div class="card">
    <h3>Control Plane Auth & Fleet</h3>
    <div class="row">
      <input id="tok" type="password" placeholder="X-FolioCast-Token">
      <button id="saveTok">Save Token</button>
      <button data-post="/stop">Stop Fleet</button>
      <button data-post="/resume">Resume Fleet</button>
      <button data-post="/action" data-body='{{"action":"restart"}}'>Restart Client</button>
      <button data-post="/diag/request" data-body='{{"level":"full"}}'>Request Full Diag</button>
    </div>
    <div id="ctrlMsg" class="msg"></div>
    <table style="margin-top:12px;">
      <thead><tr><th>Client ID</th><th>Status</th><th>Version</th><th>Mode</th><th>Battery</th><th>IP</th></tr></thead>
      <tbody>{dev_rows}</tbody>
    </table>
  </div>

  <div class="card">
    <h3>Site Configuration (<code>/api/site</code>)</h3>
    <textarea id="siteJson">{site_json}</textarea>
    <div class="row"><button id="saveSite">Save Site</button></div>
    <div id="siteMsg" class="msg"></div>
  </div>

  <div class="card">
    <h3>Feeds Configuration (<code>/api/feeds</code>)</h3>
    <textarea id="feedsJson">{feeds_json}</textarea>
    <div class="row"><button id="saveFeeds">Save Feeds</button></div>
    <div id="feedsMsg" class="msg"></div>
  </div>

  <div class="card">
    <h3>Schedule Configuration (<code>/schedule</code>)</h3>
    <textarea id="schedJson">{sched_json}</textarea>
    <div class="row"><button id="saveSched">Save Schedule</button></div>
    <div id="schedMsg" class="msg"></div>
  </div>
</div>
<script nonce="{nonce}">
const tokInput = document.getElementById("tok");
tokInput.value = localStorage.getItem("foliocast_token") || "";
document.getElementById("saveTok").addEventListener("click", () => {{
  localStorage.setItem("foliocast_token", tokInput.value.trim());
  document.getElementById("ctrlMsg").textContent = "Token saved.";
}});
async function apiPost(url, bodyObj, msgEl) {{
  const res = await fetch(url, {{
    method: "POST",
    headers: {{
      "Content-Type": "application/json",
      "X-FolioCast-Token": localStorage.getItem("foliocast_token") || ""
    }},
    body: JSON.stringify(bodyObj || {{}})
  }});
  const txt = await res.text();
  msgEl.textContent = res.ok ? "OK (" + res.status + ")" : ("Error " + res.status + ": " + txt);
}}
document.querySelectorAll("button[data-post]").forEach(btn => {{
  btn.addEventListener("click", () => apiPost(
    btn.dataset.post,
    btn.dataset.body ? JSON.parse(btn.dataset.body) : {{}},
    document.getElementById("ctrlMsg")
  ));
}});
document.getElementById("saveSite").addEventListener("click", () =>
  apiPost("/api/site", JSON.parse(document.getElementById("siteJson").value), document.getElementById("siteMsg")));
document.getElementById("saveFeeds").addEventListener("click", () =>
  apiPost("/api/feeds", JSON.parse(document.getElementById("feedsJson").value), document.getElementById("feedsMsg")));
document.getElementById("saveSched").addEventListener("click", () =>
  apiPost("/schedule", {{action: "save", config: JSON.parse(document.getElementById("schedJson").value)}}, document.getElementById("schedMsg")));
</script>
</body>
</html>"""
    return doc.encode("utf-8"), csp
