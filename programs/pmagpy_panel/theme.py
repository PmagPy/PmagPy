"""Colours and CSS shared by the applications. The plots' own are in ``pmagpy.pmagplotlib_interactive``."""
from __future__ import annotations

import colorsys

from . import FAMILY_COLOR

# Component palette: colour-blind friendly, prints well, and distinct from the
# red/blue used for the two Zijderveld projections.
COMPONENT_PALETTE = [
    "#2a9d8f",  # teal
    "#e76f51",  # terracotta
    "#7b5ea7",  # violet
    "#e9a800",  # amber
    "#3a86ff",  # azure
    "#c0392b",  # crimson
    "#6b8e23",  # olive
    "#d35400",  # pumpkin
    "#16a085",  # sea green
    "#8e44ad",  # purple
]
POINT_FILL = "#8c8c8c"           # publication style grey fill
MEAN_COLOR = "#e76f51"
LAND_COLOR = "#e9e0cc"        # Natural Earth land on the pole globe
LAND_EDGE = "#c9bda4"
OCEAN_COLOR = "#f3f7fb"
SITE_COLOR = "#2e8b57"        # sampling sites on the globe
ACCENT = FAMILY_COLOR

# a fixed mapping for the most common legacy names, then the palette in order
PRESET_COLORS = {"HT": "#2a9d8f", "LT": "#e9a800", "MT": "#7b5ea7", "mag": "#2a9d8f", "hem": "#e76f51",
                 "A": "#2a9d8f", "B": "#e76f51", "C": "#7b5ea7", "D": "#e9a800"}


class ComponentColors:
    """Assign a stable colour to every component *name* in a study.

    The same name (e.g. "HT") gets the same colour on every specimen, in the
    logger, on the equal-area plots of every level and in exported figures.
    """

    def __init__(self):
        self._colors: dict[str, str] = {}

    def __call__(self, name: str) -> str:
        if name not in self._colors:
            preset = PRESET_COLORS.get(name)
            used = set(self._colors.values())
            if preset and preset not in used:
                self._colors[name] = preset
            else:
                free = [c for c in COMPONENT_PALETTE if c not in used]
                self._colors[name] = free[0] if free else COMPONENT_PALETTE[len(self._colors) % len(COMPONENT_PALETTE)]
        return self._colors[name]

    def assign(self, name: str, color: str) -> None:
        self._colors[name] = color

    def as_dict(self) -> dict[str, str]:
        return dict(self._colors)


KPI_STYLE = "display:flex;gap:18px;flex-wrap:wrap;font-size:0.95rem;color:#2b2b2b;padding:4px 0"
KPI_ITEM = "white-space:nowrap"
SECTION_STYLE = ("font-weight:600;font-size:0.78rem;letter-spacing:.04em;text-transform:uppercase;"
                 "color:#5b6470;margin:4px 0 2px 0")
MUTED_STYLE = "color:#6b7280;font-size:0.85rem"
# the main tabs: unmistakably tabs, in the same small bold capitals as the side-panel headings. A pane too
# narrow for all of them takes them on two lines: on one, the last tabs were cut off at the pane's edge
TABS_CSS = """
:host .bk-header { border-bottom: 2px solid #1f4e9c !important; margin-bottom: 1px; gap: 0;
    height: auto !important; min-height: 30px !important; min-width: 0 !important; }
:host .bk-header .bk-headers-wrapper { flex-wrap: wrap !important; row-gap: 2px; height: auto !important;
    overflow: visible !important; min-width: 0 !important; }
:host .bk-header .bk-tab { font-weight: 600 !important; font-size: 0.78rem !important; letter-spacing: .04em;
    text-transform: uppercase; color: #5b6470 !important; background-color: #e9edf3 !important;
    border: 1px solid #d0d4da !important; border-bottom: none !important; border-radius: 6px 6px 0 0 !important;
    padding: 0 16px !important; margin: 0 4px 0 0 !important;
    height: 28px !important; display: inline-flex !important; align-items: center; box-sizing: border-box; }
:host .bk-header .bk-tab:hover { background-color: #dbe4f3 !important; color: #1f2937 !important; }
:host .bk-header .bk-tab.bk-active, :host .bk-header .bk-tab.bk-active:hover {
    background-color: #1f4e9c !important; color: #ffffff !important; border-color: #1f4e9c !important; }
:host .bk-header .bk-tab:focus, :host .bk-header .bk-tab:focus-visible { outline: none !important; }
@media (max-width: 1100px) {
    :host .bk-header .bk-tab { padding: 0 9px !important; margin: 0 2px 0 0 !important; letter-spacing: 0; }
}
"""
# native checkboxes with the accent colour: the browser then draws a white tick
CHECKBOX_CSS = """
:host input[type='checkbox'] { accent-color: #1f4e9c; width: 15px; height: 15px; appearance: auto;
    -webkit-appearance: auto; background: none; border: none; }
"""
# Tabulator turns a row's text white when it is hovered or selected, which on the pale
# component colours these tables carry leaves it barely readable. Both states keep dark
# text on a light blue — the same blue the step logger hovers with — and a selected row
# is picked out by weight rather than by colour
TABLE_ROW_CSS = """
.tabulator-row:hover { background-color: #eef3fb !important; }
.tabulator-row:hover .tabulator-cell, .tabulator-row:hover { color: #111 !important; }
.tabulator-row.tabulator-selected, .tabulator-row.tabulator-selected:hover {
    background-color: #dbe4f3 !important; font-weight: 700; }
.tabulator-row.tabulator-selected, .tabulator-row.tabulator-selected .tabulator-cell,
.tabulator-row.tabulator-selected:hover .tabulator-cell { color: #111 !important; }
"""
# result tables (the mean statistics): a handful of numbers should read as one
# block at the left, not stretch its columns across the whole width of the pane
STATS_TABLE_CSS = """
table { width: auto !important; border-collapse: collapse; font-size: 0.9rem; }
th, td { padding: 4px 0 4px 20px; text-align: right; white-space: nowrap; }
th:first-child, td:first-child { padding-left: 0; text-align: left; }
th { color: #5b6470; font-weight: 600; border-bottom: 1px solid #d0d4da; }
tbody tr:nth-child(even) td { background: #f6f7f9; }
"""
# text inputs and selects side by side get one box height
INPUT_CSS = """
:host .bk-input { height: 34px; min-height: 34px; padding-top: 0; padding-bottom: 0; box-sizing: border-box; }
"""
# outline-style button groups: the active choice is a filled button and must use white text
BUTTON_GROUP_CSS = """
.bk-btn-group .bk-btn.bk-active, .bk-btn-group .bk-btn.bk-active:hover { color: #ffffff !important;
    background-color: #1f4e9c !important; border-color: #1f4e9c !important; font-weight: 600; }
.bk-btn-group .bk-btn { color: #1f2937; }
"""
#: the keyword arguments of a RadioButtonGroup whose chosen option stands out (a filled button among outlined
#: ones): ``pn.widgets.RadioButtonGroup(options=..., **CHOICE)``. With Panel's default buttons the chosen one
#: was a shade lighter than the rest, and could not be told from them
CHOICE = dict(button_type="primary", button_style="outline", stylesheets=[BUTTON_GROUP_CSS])


def kpi(items) -> str:
    """HTML for a row of key figures; items are (label, value) or plain strings."""
    spans = []
    for it in items:
        if isinstance(it, tuple):
            spans.append(f'<span style="{KPI_ITEM}">{it[0]} <b>{it[1]}</b></span>')
        else:
            spans.append(f'<span style="{KPI_ITEM}">{it}</span>')
    return f'<div style="{KPI_STYLE}">' + "".join(spans) + "</div>"


def lighten(hex_color: str, amount: float = 0.75) -> str:
    """Blend a hex colour towards white (amount=1 is white)."""
    if amount <= 0:
        return hex_color
    hex_color = hex_color.lstrip("#")
    r, g, b = (int(hex_color[i:i + 2], 16) / 255 for i in (0, 2, 4))
    h, l, s = colorsys.rgb_to_hls(r, g, b)
    l = l + (1 - l) * amount
    r, g, b = colorsys.hls_to_rgb(h, l, s)
    return "#%02x%02x%02x" % (int(r * 255), int(g * 255), int(b * 255))


from pmagpy.pmagplotlib_interactive import darken  # noqa: E402,F401  (one shade rule for the apps and their scripts)


RAW_CSS = """
:root { --demag-accent: %(accent)s; }
.bk-root, .pn-loading { font-family: "Inter", "Helvetica Neue", Helvetica, Arial, sans-serif; }
#sidebar { padding-right: 6px; }
/* a compact header and main card: vertical space belongs to the analysis */
#header { padding: 3px 10px; height: 50px; box-sizing: border-box; }
/* the template sizes #main for its default 64px header; reclaim the difference */
#main { height: calc(100vh - 50px) !important; }
#header .title { font-size: 1.15rem; }
/* the header's items share what the logo, the title and the busy indicator leave: as wide as their content,
   they pushed the indicator past the right edge of a narrow window and the page scrolled sideways */
#header-items { flex: 1 1 auto !important; min-width: 0 !important; }
#header .app-header img, #header img.app-logo, .app-header img { height: 28px; width: auto; margin-right: 6px; }
/* the main card fills the window below the header: the template keeps 2em under it, and 15px on either side */
#main { padding: 0 6px !important; }
.card-margin > fast-card.pn-wrapper { padding: 2px 8px !important; }
.card-margin { margin: 2px 0 !important; }
.main .card-margin.stretch_both, .main .card-margin.stretch_height { height: calc(100%% - 4px) !important; }
.main-margin { margin: 2px 0 0 0 !important; height: calc(100%% - 2px) !important; }
#container { height: 100vh !important; }
.demag-section { font-weight: 600; font-size: 0.8rem; letter-spacing: .04em; text-transform: uppercase;
                 color: #5b6470; margin: 6px 0 2px 0; }
.demag-kpi { display: flex; gap: 18px; flex-wrap: wrap; font-size: 0.95rem; color: #2b2b2b; padding: 4px 0; }
.demag-kpi span { white-space: nowrap; }
.demag-kpi b { color: #111; }
.demag-muted { color: #6b7280; font-size: 0.85rem; }
""" % {"accent": ACCENT}


def asset_data_uri(path: str) -> str:
    """Embed an image as a data URI (Panel templates take URLs, not files).

    Takes a full path: assets belong to an application, not to this toolkit,
    so there is no directory for it to guess at.
    """
    import base64
    with open(path, "rb") as fh:
        return "data:image/png;base64," + base64.b64encode(fh.read()).decode("ascii")
