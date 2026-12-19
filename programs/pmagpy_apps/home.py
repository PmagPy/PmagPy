"""
The Home page: a start page until a directory is open, then that directory as
the subject, the workflow as a strip, the applications as a list of doors.

The start page offers the ways in — open a folder, download a contribution from
MagIC, explore the shipped example — and lists the recently opened directories;
nothing is loaded behind it. Once a directory is open, Home reads everything it
says from an :class:`~pmagpy_apps.inventory.Inventory` and renders it as HTML on
the shared shell. It has three faces, decided by what the directory holds — a
MagIC contribution, lab files not yet converted, or nothing — and the same layout
in all three. There is no form on it; its controls are buttons — "Convert files…"
(the Convert page, :mod:`.convert`), "Metadata…" (the tables in a grid,
:mod:`.metadata`), "Upload…", "Download from MagIC…" and "Change directory…"
(dialogs), "Start page" (back) — and the one that is the next thing to do is
primary.
"""
from __future__ import annotations

import html
import importlib.util
import os
import re
from dataclasses import dataclass
from datetime import datetime
from typing import List, Optional
from urllib.parse import quote

import panel as pn
import param

from pmagpy_app_magic_tools.magic_project import MAGIC_UPGRADE_URL
from pmagpy_panel import app_color, datasets, runtime, text_on
from pmagpy_panel.chooser import DirectoryChooser
from pmagpy_panel.widgets import LayoutHold
from . import APP, EDITIONS, Edition
from .inventory import FileRole, Inventory, take_inventory

# ----- which applications there are ------------------------------------------------


@dataclass(frozen=True)
class Application:
    """A door on the Analyze list.

    Attributes:
        name: as shown on the page.
        app_id: the served path (``/<app_id>``) and the package that serves it.
        kinds: the experiment kinds (inventory keys) it can work on; the door is
            shut, with the reason, when the directory has none of them.
        absent: what to say when the directory has none of those kinds.
    """
    name: str
    app_id: str
    kinds: tuple
    absent: str

    @property
    def color(self) -> str:
        """The application's colour — the same one its own header wears (:data:`pmagpy_panel.APP_COLORS`)."""
        return app_color(self.app_id)

    @property
    def built(self) -> bool:
        """The application's package can be imported: the door leads somewhere."""
        return importlib.util.find_spec(self.app_id) is not None


APPLICATIONS = (
    Application("Directions", "pmagpy_directions", ("demag",), "no demagnetization steps in this directory"),
    Application("Intensity", "pmagpy_intensity", ("pi",), "no paleointensity experiments in this directory"),
    # the kinds Rock magnetism reads (inventory.ROCK_RULES) and those it does not yet (inventory.UNREAD_RULES),
    # whose door says so; FORC diagrams are drawn there too
    Application("Rock magnetism", "pmagpy_rockmag", ("hys", "bcr", "irm", "forc", "chi_t", "ms_t", "low_t", "arm",
                                                     "lowrie", "chi_h", "lt_other", "thermo"),
                "no rock-magnetic measurements in this directory"),
    Application("Anisotropy", "pmagpy_anisotropy", ("aniso",), "no anisotropy experiments in this directory"),
)


def app_link(app_id: str, directory: str) -> str:
    """The URL that opens an application on a directory, on the server this page came from."""
    return f"/{app_id}?dir={quote(directory)}"


def home_link(directory: str) -> str:
    return app_link(APP.app_id, directory)


# ----- the session -------------------------------------------------------------------


START_STATUS = "no directory open"


class HubSession(param.Parameterized):
    """The directory this session holds, and what is in it.

    ``landing`` is True while no directory is open: the page is the start page
    (open a folder, download from MagIC, explore the example, or a recent
    directory). :meth:`load` turns the page to a directory; :meth:`start` comes
    back. A directory opened is remembered in the shared recent list unless the
    caller says not to (the example is not "recent").
    """
    directory = param.String(default="")
    status = param.String(default=START_STATUS)
    landing = param.Boolean(default=True)

    def __init__(self, directory: str = "", recent_file: str = "", **params):
        super().__init__(**params)
        self.recent_file = recent_file
        self.inventory: Inventory = Inventory(directory="")
        self.copy_id: Optional[str] = None       # which working copy the directory was when it was opened
        if directory:
            self.load(directory)

    def load(self, directory: str, remember: bool = True) -> bool:
        """Take the directory's inventory and make it the session's. False when it is not a directory.

        A MagIC directory is opened where every application works on it: the
        study itself, or -- when the output is kept out of it (the desktop
        build) -- the working copy all of them share
        (:func:`pmagpy_panel.datasets.working_directory`), so the Metadata
        page and the applications edit one set of tables.
        """
        target = os.path.abspath(os.path.expanduser(directory)) if directory else directory
        if target and datasets.looks_like_magic_dir(target):
            try:
                target = datasets.working_directory(target)
            except OSError as exc:
                self.status = f"Could not make a working copy of {target}: {exc}"
                return False
        inv = take_inventory(target)
        if not os.path.isdir(inv.directory):
            self.status = inv.error
            return False
        self.inventory = inv
        self.copy_id = datasets.copy_id(inv.directory)
        if remember and self.recent_file:
            # the study the analyst chose, not its working copy
            datasets.remember_recent(self.recent_file, datasets.working_copy_source(inv.directory) or inv.directory)
        self.status = _status(inv)
        self.landing = False
        if inv.directory == self.directory:
            self.param.trigger("directory")   # the same directory with new contents (a download landed in it)
        else:
            self.directory = inv.directory     # last: watchers rebuild the page from the new inventory
        return True

    def check_folder(self) -> None:
        """Before a page writes into the directory (a Metadata save).

        Raises:
            WorkingCopyReplaced: the working copy opened here was set aside and a new one made in its
                place ("Start a fresh copy" in another window): this window would write into the new one.
        """
        from pmagpy_panel.autosave import COPY_REPLACED, WorkingCopyReplaced
        if self.directory and datasets.copy_id(self.directory) != self.copy_id:
            raise WorkingCopyReplaced(COPY_REPLACED)

    def start(self) -> None:
        """Close the directory and go back to the start page."""
        self.inventory = Inventory(directory="")
        self.landing = True
        self.status = START_STATUS
        if self.directory:
            self.directory = ""
        else:
            self.param.trigger("directory")

    def recent(self) -> List[str]:
        """Recently opened directories that still exist, most recent first."""
        if not self.recent_file:
            return []
        return [d for d in datasets.load_recent(self.recent_file) if os.path.isdir(d)]


def _status(inv: Inventory) -> str:
    if inv.is_magic:
        n = len([t for t in inv.tables if t != "contribution"])
        return f"{inv.name} loaded · {n} tables"
    if inv.is_empty:
        return f"{inv.name} · empty"
    if inv.is_magic_2_5:
        return f"{inv.name} · MagIC 2.5 tables, not read"
    return f"{inv.name} · no MagIC tables yet"


#: what Home says of MagIC 2.5 tables (or a 2.5 contribution file) in a folder with no MagIC 3 tables
MAGIC_2_5_HTML = ("MagIC 2.5 tables, which PmagPy no longer reads. Upgrade them with MagIC's tool "
                  f'(<a href="{MAGIC_UPGRADE_URL}" target="_blank">{MAGIC_UPGRADE_URL}</a>) and open the result.')


# ----- rendering -----------------------------------------------------------------------

CSS = """
:host { --accent:#1f4e9c; --ink:#2b2b2b; --muted:#6b7280; --line:#e3e6ea; --ok:#2e8b57; --warn:#d97706; --off:#9aa1ab; }
.home { font-size:15px; color:var(--ink) }
.section { font-weight:600; font-size:.78rem; letter-spacing:.04em; text-transform:uppercase; color:var(--muted); margin:0 0 8px }
.home h1 { font-size:2rem; font-weight:600; margin:2px 0 4px; letter-spacing:-.01em; line-height:1.1;
           overflow-wrap:anywhere }     /* a long directory name wraps rather than running under the buttons */
.path { color:var(--muted); font-size:.85rem; font-family:ui-monospace,Menlo,monospace; overflow-wrap:anywhere }
.ref { color:var(--muted); font-size:.9rem; margin:2px 0 0 }
.ref a { color:var(--accent); text-decoration:none }
.kpi { display:flex; gap:22px; flex-wrap:wrap; font-size:.95rem; margin:16px 0 4px; font-variant-numeric:tabular-nums }
.kpi b { font-weight:600 }
.kpi .sep { color:#c9ced6 }
.kinds { display:flex; gap:8px; flex-wrap:wrap; margin:10px 0 0 }
.kind { border:1px solid var(--line); background:#fff; border-radius:999px; padding:3px 10px; font-size:.82rem }
.kind span { color:var(--muted) }
.empty { color:var(--muted); font-size:.95rem; margin:14px 0 0; max-width:62ch; line-height:1.5 }
.empty code { font-size:.9em }
.strip { display:grid; grid-template-columns:repeat(4,1fr); margin:28px 0 0; border:1px solid var(--line); border-radius:8px; background:#fff; overflow:hidden }
.stage { padding:14px 18px; border-right:1px solid var(--line); position:relative; min-height:74px }
.stage:last-child { border-right:0 }
.stage.next { background:#eef3fb }
.stage .name { font-weight:600; font-size:.95rem; display:flex; align-items:center; gap:8px }
.stage .state { font-size:.85rem; color:var(--muted); margin-top:4px; padding-right:8px }
.dot { width:9px; height:9px; border-radius:50%; display:inline-block; flex:none }
.dot.ok { background:var(--ok) } .dot.warn { background:var(--warn) } .dot.off { background:#d5d9df; border:1px solid #b9bfc7 }
.bars { display:flex; flex-direction:column; gap:10px }
.bar { --c:var(--accent); --c-ink:#fff; background:#fff; border:1px solid var(--line); border-radius:10px; padding:15px 16px 15px 20px;
       display:flex; align-items:center; gap:18px; border-left:7px solid var(--c); color:inherit; text-decoration:none;
       transition:box-shadow .12s, transform .12s }
.bar h3 { margin:0; font-size:1.1rem; font-weight:650; width:180px; flex:none; letter-spacing:-.005em }
.bar .fact { font-size:.92rem; color:var(--muted); flex:1 }
.bar .open { background:var(--c); color:var(--c-ink); font-weight:600; font-size:.88rem; padding:7px 16px; border-radius:7px; white-space:nowrap }
a.bar:hover { box-shadow:0 2px 10px rgba(0,0,0,.10); transform:translateY(-1px) }
a.bar:hover .open { filter:brightness(.93) }
.bar.disabled { border-left-color:color-mix(in srgb, var(--c) 30%, #fff); background:#fbfbfc }
.bar.disabled h3 { color:#7b8390 }
.bar.disabled .open { background:transparent; color:var(--off); font-weight:500; padding:7px 0 }
.box { background:#fff; border:1px solid var(--line); border-radius:8px; padding:12px 16px; margin-bottom:18px }
.box table { border-collapse:collapse; width:100%; font-size:.88rem }
.box td { padding:3px 0; border-bottom:1px solid #f0f2f4 }
.box tr:last-child td { border-bottom:0 }
.box td.n { text-align:right; color:var(--muted); font-variant-numeric:tabular-nums; white-space:nowrap; padding-left:12px }
.box td.file { font-family:ui-monospace,Menlo,monospace; font-size:.82rem; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; max-width:220px }
.box .none { color:var(--muted); font-size:.88rem }
.start .lead { color:var(--ink); font-size:1.12rem; white-space:nowrap; margin:14px 0 22px }
.start .tagline { color:var(--muted); font-size:.95rem; margin:-14px 0 22px }
.door h3 { margin:0 0 6px; font-size:1.15rem; font-weight:650; letter-spacing:-.005em }
.door p { margin:0 0 14px; color:var(--muted); font-size:.93rem; line-height:1.5; min-height:4.5em; max-width:48ch }
.recent { margin:0 -16px; padding:0 }
.recent li { list-style:none; font-size:.88rem; border-bottom:1px solid #f0f2f4 }
.recent li:last-child { border-bottom:0 }
.recent li a { display:block; padding:7px 16px; text-decoration:none; color:var(--accent) }
.recent li a:hover { background:#eef3fb }
.recent li .n { font-weight:600 }
.recent li .n::after { content:" →"; color:var(--muted); font-weight:400 }
.gos { display:flex; flex-direction:column; gap:8px; margin:2px 0 0; max-width:820px }
.go { --c:var(--accent); --c-ink:#fff; display:flex; align-items:center; gap:14px; text-decoration:none; color:inherit;
      background:#fff; border:1px solid var(--line); border-left:5px solid var(--c); border-radius:8px; padding:7px 12px 7px 10px }
.go .open { background:var(--c); color:var(--c-ink); font-weight:600; font-size:.86rem; padding:5px 12px; border-radius:6px;
            white-space:nowrap; flex:none; min-width:200px; text-align:center }
.go .fact { font-size:.9rem; color:var(--muted) }
a.go:hover { box-shadow:0 2px 8px rgba(0,0,0,.10) }
a.go:hover .open { filter:brightness(.93) }
.go-note { color:var(--muted); font-size:.85rem; margin:8px 0 0; max-width:820px; line-height:1.45 }
.recent li .p { color:var(--muted); font-size:.78rem; font-family:ui-monospace,Menlo,monospace; display:block;
                overflow:hidden; text-overflow:ellipsis; white-space:nowrap }
"""


def fmt(n: int) -> str:
    return f"{n:,}"


shorten_home = datasets.shorten_home


def _esc(text: str) -> str:
    return html.escape(str(text), quote=True)


def title_html(inv: Inventory) -> str:
    """The directory's name, over its path and the buttons."""
    label = "MagIC directory" if inv.is_magic else "Directory"
    return f'<div class="home"><div class="section">{label}</div><h1>{_esc(inv.name)}</h1></div>'


def ref_html(inv: Inventory) -> str:
    """Under the title, at full width: the path, then contribution · DOI · contributor or what the directory lacks."""
    source = datasets.working_copy_source(inv.directory)
    if source and os.path.realpath(source) != os.path.realpath(inv.directory):
        tip = (f"an earlier version of PmagPy worked on {source} in this copy; the applications now work in the study "
               f"folder itself"
               if datasets.is_superseded_copy(inv.directory) else
               f"{source} ships with PmagPy or cannot be written, so every application reads and writes this copy of it")
        lines = [f'<div class="path">{_esc(shorten_home(source))}</div>',
                 f'<div class="path" title="{_esc(tip)}">working copy · {_esc(shorten_home(inv.directory))}</div>']
        stale = datasets.earlier_copy_note(inv.directory) or datasets.stale_copy_note(inv.directory)
        if stale:
            lines.append(f'<div class="ref" style="color:var(--warn)">{_esc(stale)}</div>')
    else:
        lines = [f'<div class="path">{_esc(shorten_home(inv.directory))}</div>']
        note = datasets.working_copy_note(inv.directory)
        if note:
            lines.append(f'<div class="path">{_esc(note)}</div>')
        earlier = datasets.earlier_copy_note(inv.directory)
        if earlier:
            lines.append(f'<div class="ref" style="color:var(--warn)">{_esc(earlier)}</div>')
    c = inv.contribution
    if inv.is_magic and c:
        bits = []
        if c.get("id"):
            bits.append(f"MagIC contribution {_esc(c['id'])}")
        if c.get("reference"):
            ref = c["reference"]
            bits.append(f'<a href="https://doi.org/{_esc(ref)}" target="_blank">doi:{_esc(ref)}</a>'
                        if ref[:3] == "10." else _esc(ref))
        if c.get("contributor"):
            bits.append(_esc(c["contributor"]))
        if bits:
            lines.append(f'<div class="ref">{" · ".join(bits)}</div>')
    elif inv.is_empty:
        lines.append('<div class="ref">Empty</div>')
    elif inv.has_level_tables:
        lines.append('<div class="ref">No measurements yet</div>')
    elif inv.is_magic_2_5:
        lines.append('<div class="ref">MagIC 2.5 tables</div>')
    elif not inv.is_magic:
        lines.append('<div class="ref">No MagIC tables yet</div>')
    return f'<div class="home">{"".join(lines)}</div>'


def facts_html(inv: Inventory) -> str:
    """The count line and the experiment chips, or the paragraph that says what to do instead."""
    if inv.is_magic:
        items = [f"<span><b>{fmt(inv.counts[k])}</b> {k if inv.counts[k] != 1 else k[:-1]}</span>"
                 for k in ("locations", "sites", "samples", "specimens", "measurements") if inv.counts.get(k)]
        kpi = '<div class="kpi">' + '<span class="sep">·</span>'.join(items) + "</div>"
        chips = "".join(
            f'<span class="kind">{_esc(k.label)} <span>{fmt(k.specimens)} specimen{"s" if k.specimens != 1 else ""}'
            f'{" · " + _esc(k.detail) if k.detail else ""}</span></span>' for k in inv.kinds)
        return f'<div class="home">{kpi}<div class="kinds">{chips}</div></div>'
    if inv.is_empty:
        text = ("This directory is empty. Copy your measurement files into it and convert them, or download "
                "a published contribution from MagIC by its ID or DOI. The MagIC tables are then written to this "
                "directory and shown on this page.")
    elif inv.has_level_tables:
        have = [f"<b>{fmt(inv.counts[k])}</b> {k if inv.counts[k] != 1 else k[:-1]}"
                for k in ("locations", "sites", "samples", "specimens") if inv.counts.get(k)]
        text = (f"{', '.join(have)}, but no measurements yet (the tables created from a field notebook or a sample list). "
                + (f"Convert the {_esc(inv.format_guess)} files here next, adding to these tables."
                   if inv.lab_files else
                   "Copy the lab files into this directory and convert them, adding to these tables.")
                + " The measurements are then linked to these samples, and the analysis applications become available.")
    elif inv.is_magic_2_5 and not inv.files:
        text = MAGIC_2_5_HTML
    else:
        n = len(inv.files)
        if inv.format_key == "cit":
            guess = " They look like CIT specimen files with a <code>.sam</code> index."
        elif inv.format_key == "magic":
            guess = " They include a MagIC contribution file, which can be unpacked into the tables."
        elif inv.format_key:
            guess = f" They look like {_esc(inv.format_guess)} files."
        else:
            guess = ""
        lead = (f"{MAGIC_2_5_HTML} The folder also has {fmt(n)} other file{'s' if n != 1 else ''}." if inv.is_magic_2_5
                else f"{fmt(n)} file{'s' if n != 1 else ''}, none of them MagIC tables.")
        text = f"{lead}{guess} Convert them with the button above. This page shows the tables once they are written."
    return f'<div class="home"><p class="empty">{text}</p></div>'


def stages(inv: Inventory, edition: Optional[Edition] = None) -> list:
    """(name, state class, one line, is-next) for Import → Metadata → Analyze → Upload.

    An edition without the Metadata or Upload page leaves those stages out.
    """
    edition = edition or EDITIONS["full"]
    wanted = ["Import"] + (["Metadata"] if edition.has_page("metadata") else []) + ["Analyze"] \
        + (["Upload"] if edition.has_page("upload") else [])
    return [s for s in _stages(inv) if s[0] in wanted]


def _stages(inv: Inventory) -> list:
    if not inv.is_magic:
        if inv.is_empty:
            imp = ("warn", "convert files, or download from MagIC")
        elif inv.is_magic_2_5 and not inv.files:
            imp = ("warn", "MagIC 2.5 tables · upgrade them with MagIC's tool")
        elif inv.has_level_tables:
            n = len(inv.lab_files)
            imp = ("warn", "samples and sites imported; " + (f"{fmt(n)} file{'s' if n != 1 else ''} to convert · {inv.format_guess}?"
                                                      if n else "measurements to convert"))
        else:
            n = len(inv.files)
            imp = ("warn", f"{fmt(n)} file{'s' if n != 1 else ''} to convert" + (f" · {inv.format_guess}?" if inv.format_guess else ""))
        return [("Import", *imp, True), ("Metadata", "off", "after import", False),
                ("Analyze", "off", "after import", False), ("Upload", "off", "after import", False)]
    others = [f for f in inv.files if f.role]
    if inv.conversions:
        # the conversion log says what the tables came from
        imp = ("ok", converted_from(inv))
    elif not others:
        imp = ("ok", "tables in place")
    else:
        imp = ("ok", f"{len(others)} {inv.format_guess} file{'s' if len(others) != 1 else ''} with the tables")
    if inv.gaps:
        g = inv.gaps[0]
        more = len(inv.gaps) - 1
        meta = ("warn", f"{g.label} missing ({fmt(g.n)})" + (f" · {more} more gap{'s' if more != 1 else ''}" if more else ""))
    else:
        meta = ("ok", "no gaps found")
    a = inv.analysis
    parts = []
    if a.get("specimens_interpreted"):
        parts.append(f"{fmt(a['specimens_interpreted'])} specimens interpreted")
    if a.get("site_means"):
        parts.append(f"{fmt(a['site_means'])} site means")
    if a.get("site_intensities"):
        parts.append(f"{fmt(a['site_intensities'])} site intensities")
    ana = ("ok", " · ".join(parts)) if parts else ("warn", "nothing interpreted yet")
    if inv.uploads:
        built = os.path.getmtime(os.path.join(inv.directory, inv.uploads[0]))
        when = f"{datetime.fromtimestamp(built):%-d %b %Y %H:%M}"
        changed = upload_out_of_date(inv)
        up = (("warn", f"{inv.uploads[0]} is out of date: {changed} changed after it was built ({when})")
              if changed else ("ok", f"{inv.uploads[0]} · built {when}"))
    else:
        up = ("off", "upload file not built yet")
    return [("Import", *imp, False), ("Metadata", *meta, False), ("Analyze", *ana, not parts),
            ("Upload", *up, bool(parts) and not inv.gaps and (not inv.uploads or bool(upload_out_of_date(inv))))]


def upload_out_of_date(inv: Inventory) -> str:
    """What changed after the newest upload file was built ('' when nothing did, or there is none).

    The tables (a Metadata save, an export from an application) or an application's autosave
    (interpretations not yet exported) written after it: the file no longer holds the study as it is.
    """
    if not inv.uploads:
        return ""
    try:
        built = os.path.getmtime(os.path.join(inv.directory, inv.uploads[0]))
    except OSError:
        return ""

    def newer(path: str) -> bool:
        try:
            return os.path.getmtime(path) > built + 1          # the build writes its own file last
        except OSError:
            return False
    tables = [name for name, table in inv.tables.items() if newer(table.path)]
    if tables:
        return "the tables" if len(tables) > 1 else f"the {tables[0]} table"
    saved = [n for n in os.listdir(inv.directory) if n.startswith("pmagpy_") and n.endswith("_autosave.json")]
    if any(newer(os.path.join(inv.directory, n)) for n in saved):
        return "interpretations (not yet exported to the tables)"
    return ""


def converted_from(inv: Inventory) -> str:
    """'converted from 10 CIT files · 2 Sep 2026' — the log's account of the tables, latest conversion dated.

    For tables that came from MagIC (:func:`pmagpy_panel.datasets.from_magic`) the line says so first,
    then what PmagPy converted into them: 'contribution 20549 from MagIC · 2 JR6 files added · …'. A
    download's entry (format ``magic``, no files) names the contribution and dates the download.
    """
    last = inv.conversions[-1]
    unpacks = [e for e in inv.conversions if e.get("format") == "magic"]
    added = [e for e in inv.conversions if e.get("format") != "magic"]
    if unpacks or datasets.from_magic(inv.directory):
        names = _logged_files(unpacks)
        if names:
            what = f"unpacked from {names[0]}" if len(names) == 1 else f"unpacked from {len(names)} contribution files"
        else:
            values = unpacks[-1].get("values", {}) if unpacks else {}
            magic_id = values.get("id") or inv.contribution.get("id", "")
            what = f"contribution {magic_id} from MagIC" if magic_id else "a contribution from MagIC"
        if added:
            what += " · " + _described_files(added) + " added"
    else:
        what = "converted from " + _described_files(inv.conversions)
    try:
        when = datetime.fromisoformat(last.get("when", ""))
        what += f" · {when:%-d %b %Y}"
    except ValueError:
        pass
    if len(inv.conversions) > 1:
        what += f" · {len(inv.conversions)} conversions"
    return what


def _logged_files(entries) -> List[str]:
    """The files the log entries name, each once, in the order they were converted."""
    return list(dict.fromkeys(name for entry in entries for name in entry.get("files", [])))


def _described_files(entries) -> str:
    """'PI47-.sam (CIT)' or '10 CIT files': what the entries converted, with the format when they share one."""
    files = _logged_files(entries)
    # the format's name without its gloss: 'JR6', not 'JR6 (.jr6)', which would read 'AF.jr6 (JR6 (.jr6))'
    labels = {re.sub(r"\s*\([^()]*\)$", "", e.get("label") or e.get("format", "")) for e in entries} - {""}
    label = labels.pop() if len(labels) == 1 else ""
    if len(files) == 1:
        return files[0] + (f" ({label})" if label else "")
    return f"{fmt(len(files))} {label + ' ' if label else ''}files"


def strip_html(inv: Inventory, edition: Optional[Edition] = None) -> str:
    cells = [f'<div class="stage{" next" if nxt else ""}"><div class="name"><span class="dot {cls}"></span>{name}</div>'
             f'<div class="state">{_esc(line)}</div></div>' for name, cls, line, nxt in stages(inv, edition)]
    return (f'<div class="home"><div class="strip" style="grid-template-columns:repeat({len(cells)},1fr)">'
            f'{"".join(cells)}</div></div>')


def bars_html(inv: Inventory, applications=APPLICATIONS) -> str:
    bars = []
    for app in applications:
        present = [inv.kind(k) for k in app.kinds if inv.kind(k)]
        if not inv.is_magic and not present:          # tensors in specimens.txt open Anisotropy without measurements
            bars.append(_bar(app, "no measurements yet", None))
        elif not present:
            bars.append(_bar(app, app.absent, None))
        elif not app.built:
            bars.append(_bar(app, f"{_qualifier(present)} · not built yet", None, "Not yet"))
        elif all(k.key in inv.unsupported for k in present):
            reasons = "; ".join(dict.fromkeys(inv.unsupported[k.key] for k in present))
            bars.append(_bar(app, f"{_qualifier(present)} · {reasons}", None, "Not yet"))
        else:
            usable = [k for k in present if k.key not in inv.unsupported]
            unread = [k for k in present if k.key in inv.unsupported]
            fact = holds_text(usable) + "".join(f" · {_kind_words(k)}: {inv.unsupported[k.key]}" for k in unread)
            bars.append(_bar(app, fact, app_link(app.app_id, inv.directory)))
    return f'<div class="home"><div class="section">Analyze</div><div class="bars">{"".join(bars)}</div></div>'


@dataclass(frozen=True)
class Offer:
    """An application the study's data can be opened in.

    Attributes:
        app: the application.
        what: what it will show, e.g. '48 specimens with AF demagnetization'.
        href: the link that opens it on the study (the hub's; the browser edition makes its own).
    """
    app: Application
    what: str
    href: str


def offers(inv: Inventory, applications=APPLICATIONS, built_only: bool = True) -> List[Offer]:
    """The applications that can open the study, for the kinds of data it holds, in the order of `applications`.

    An application whose kinds are absent, or that cannot read any of them yet, is left out: the
    hand-off offers only what leads somewhere. ``built_only=False`` keeps an application whose
    package is not installed here (the browser edition, which builds them all, asks that).
    """
    out = []
    for app in applications:
        present = [inv.kind(k) for k in app.kinds if inv.kind(k)]
        usable = [k for k in present if k.key not in inv.unsupported]
        if not usable or (built_only and not app.built):
            continue
        out.append(Offer(app, holds_text(usable), app_link(app.app_id, inv.directory)))
    return out


def holds_text(kinds) -> str:
    """What an application would open, by specimens: '639 specimens with AF and thermal demagnetization',
    '5 specimens with hysteresis, 3 with backfield'."""
    parts = []
    for k in kinds:
        words = _kind_words(k)
        if not k.specimens:
            parts.append(words)
        elif not parts:
            parts.append(f"{fmt(k.specimens)} specimen{'s' if k.specimens != 1 else ''} with {words}")
        else:
            parts.append(f"{fmt(k.specimens)} with {words}")
    return ", ".join(parts)


def _kind_words(k) -> str:
    """One kind in words: 'AF and thermal demagnetization', 'Thellier experiments (IZZI, ZI)', 'hysteresis'."""
    if k.key == "demag":
        return (" and ".join(k.details) + " demagnetization") if k.details else "demagnetization"
    label = k.label
    if label[1:] == label[1:].lower() and k.key != "pi":     # Thellier, FORC, IRM, Ms–T keep their capitals
        label = label[:1].lower() + label[1:]
    if k.key == "pi":
        label = ("paleointensity" if label == "Paleointensity" else label) + " experiments"
    return label + (f" ({k.detail})" if k.detail else "")


#: under the hand-off on the hub's pages: where an application works and the way back
HUB_HANDOFF_NOTE = ("Each application opens this study and saves its work in it. “← PmagPy Apps” at the top left of "
                    "an application comes back to this study's Home page (Convert, Metadata, Upload).")


def handoff_html(found: List[Offer], heading: str = "Analyze", note: str = HUB_HANDOFF_NOTE) -> str:
    """'Open in Directions →' for each offer, in the application's colour, with what it will show; '' for none."""
    if not found:
        return ""
    rows = "".join(
        f'<a class="go" style="--c:{o.app.color};--c-ink:{text_on(o.app.color)}" href="{_esc(o.href)}">'
        f'<span class="open">Open in {_esc(o.app.name)} →</span><span class="fact">{_esc(o.what)}</span></a>'
        for o in found)
    return (f'<div class="home"><div class="section">{_esc(heading)}</div><div class="gos">{rows}</div>'
            + (f'<div class="go-note">{_esc(note)}</div>' if note else "") + "</div>")


class OpenIn:
    """The hand-off on a page other than Home: "Open in Directions →" and the rest, for the kinds of data the
    session's study holds, each with what it will show. Hidden while there is nothing to open.

    Args:
        follow: refresh whenever the session's directory changes (False: the caller says when, as the
            Convert page does, which shows it only once a conversion has written tables).
    """

    def __init__(self, session: HubSession, applications=APPLICATIONS, heading: str = "Analyze",
                 note: str = HUB_HANDOFF_NOTE, follow: bool = True):
        self.s = session
        self.applications, self.heading, self.note = applications, heading, note
        self.pane = pn.pane.HTML("", stylesheets=[CSS], sizing_mode="stretch_width", margin=(24, 10, 10, 10),
                                 visible=False)
        if follow:
            session.param.watch(lambda e: self.refresh(), "directory")
            self.refresh()

    def refresh(self) -> None:
        inv = self.s.inventory
        found = offers(inv, self.applications) if inv.is_magic else []
        self.pane.object = handoff_html(found, self.heading, self.note)
        self.pane.visible = bool(found)

    def hide(self) -> None:
        self.pane.visible = False


def _qualifier(kinds) -> str:
    """What an application would open, without the counts: 'AF and thermal demagnetization, hysteresis'."""
    return ", ".join(_kind_words(k) for k in kinds)


def _bar(app: Application, fact: str, href: Optional[str], shut: str = "—") -> str:
    """One door, in the application's colour: a filled "Open in … →" when it leads somewhere, a faint edge when shut."""
    paint = f'style="--c:{app.color};--c-ink:{text_on(app.color)}"'
    if href:
        return (f'<a class="bar" {paint} href="{_esc(href)}"><h3>{_esc(app.name)}</h3><div class="fact">{_esc(fact)}</div>'
                f'<div class="open">Open in {_esc(app.name)} →</div></a>')
    return (f'<div class="bar disabled" {paint}><h3>{_esc(app.name)}</h3><div class="fact">{_esc(fact)}</div>'
            f'<div class="open">{shut}</div></div>')


def aside_html(inv: Inventory) -> str:
    """The files waiting in a directory that has no MagIC tables yet — what Import will work on.

    Empty for a MagIC directory: the counts line already says what is in the
    tables, and the files beside them are the Convert page's business.
    """
    if inv.is_magic:
        return ""
    files = inv.files or ([FileRole(n, "MagIC 2.5, not read") for n in inv.magic_2_5] if inv.is_magic_2_5 else [])
    shown = files[:6]
    rows = "".join(f'<tr><td class="file" title="{_esc(f.name)}">{_esc(f.name)}</td><td class="n">{_esc(f.role)}</td></tr>' for f in shown)
    if len(files) > len(shown):
        rows += f'<tr><td class="file" style="color:var(--muted)">and {len(files) - len(shown)} more</td><td class="n"></td></tr>'
    if inv.folders and not files:
        rows = f'<tr><td class="none">{inv.folders} folder{"s" if inv.folders != 1 else ""}, no files</td></tr>'
    body = f"<table>{rows}</table>" if rows else '<div class="none">none</div>'
    return f'<div class="home"><div class="section">Files</div><div class="box">{body}</div></div>'


def recent_html(recent: List[str]) -> str:
    """The recently opened directories as links, for the start page. Empty when there are none."""
    items = "".join(                              # the whole row is the link, name and path alike
        f'<li><a href="{_esc(home_link(d))}" title="{_esc(d)}"><span class="n">{_esc(os.path.basename(d.rstrip(os.sep)) or d)}</span>'
        f'<span class="p">{_esc(shorten_home(d))}</span></a></li>' for d in recent)
    if not items:
        return ""
    return f'<div class="home"><div class="section">Recent</div><div class="box"><ul class="recent">{items}</ul></div></div>'


START_HTML = '<div class="home start"><p class="lead">Get going with PmagPy Apps by navigating to data</p></div>'
EXAMPLE_NAME = "McMurdo"


@dataclass(frozen=True)
class Door:
    """One way in, on the start page.

    Attributes:
        attribute: the :class:`HomeView` attribute holding its button.
        title, text: what the card says.
        label: the button's words.
        color: the card's top rule.
    """
    attribute: str
    title: str
    text: str
    label: str
    color: str


DOORS = (
    Door("open_btn", "Open MagIC data",
         "A directory of MagIC tables on this computer, such as a study in progress or a contribution you downloaded "
         "earlier.",
         "Open a directory…", "#1f4e9c"),
    Door("download_start_btn", "Download from MagIC",
         "A published contribution, found by its MagIC ID or the DOI of the paper. Its tables are saved in a folder "
         "you choose and opened here.", "Download…", "#6d4fc2"),
    Door("convert_start_btn", "Convert measurement files",
         "Lab files (CIT, 2G, JR6, AGICO, MPMS, VSM and more) are converted to MagIC tables in their folder, which then "
         "opens here.", "Choose the files' folder…", "#d97706"),
    Door("example_btn", "Explore an example",
         f"The {EXAMPLE_NAME} Sound volcanics (Lawrence et al. 2009, MagIC 13436), included with PmagPy: "
         "demagnetization, paleointensity, hysteresis and anisotropy data in one study.",
         "Explore the example", "#2e8b57"),
)


# ----- the view ------------------------------------------------------------------------


class HomeView:
    """Home as Panel objects: the start page while nothing is open, the directory page after; rebuilt
    whenever the session's directory changes.

    Args:
        edition: which doors, pages and applications to offer (the full family
            by default).
    """

    def __init__(self, session: HubSession, edition: Optional[Edition] = None):
        self.s = session
        self.edition = edition or EDITIONS["full"]
        self.applications = tuple(a for a in APPLICATIONS if self.edition.offers(a.app_id))
        # the start page
        lead = START_HTML
        if self.edition.tagline:
            lead = lead.replace("</p></div>", f'</p><p class="tagline">{_esc(self.edition.tagline)}</p></div>')
        self.start_heading = pn.pane.HTML(lead, stylesheets=[CSS], sizing_mode="stretch_width")
        self.doors = []
        shown = []
        for door in DOORS:
            button = pn.widgets.Button(name=door.label, button_type="primary", width=220, margin=(0, 0, 6, 0),
                                       stylesheets=[f".bk-btn-primary, .bk-btn-primary:hover, .bk-btn-primary:focus "
                                                    f"{{ background-color:{door.color} !important; border-color:{door.color} !important }}"
                                                    ".bk-btn-primary:hover { filter:brightness(.92) }"])
            setattr(self, door.attribute, button)
            card = pn.Column(
                pn.pane.HTML(f'<div class="home door"><h3>{_esc(door.title)}</h3><p>{_esc(door.text)}</p></div>',
                             stylesheets=[CSS], sizing_mode="stretch_width"),
                button, sizing_mode="stretch_width", margin=(0, 10, 16, 0),
                styles={"background": "#fff", "border": "1px solid #e3e6ea", "border-top": f"5px solid {door.color}",
                        "border-radius": "10px", "padding": "18px 20px 14px", "box-shadow": "0 1px 3px rgba(0,0,0,.05)"})
            self.doors.append(card)
            if door.attribute in self.edition.doors:          # every button exists; the edition says which are shown
                shown.append(card)
        self.recent_pane = pn.pane.HTML("", stylesheets=[CSS], sizing_mode="stretch_width", margin=(20, 0, 0, 0))
        self.example_btn.on_click(lambda e: self.open_example())
        # the directory page
        self.heading = pn.pane.HTML("", stylesheets=[CSS], sizing_mode="stretch_width")
        self.ref = pn.pane.HTML("", stylesheets=[CSS], sizing_mode="stretch_width", margin=(-6, 10, 0, 10))
        self.facts = pn.pane.HTML("", stylesheets=[CSS], sizing_mode="stretch_width")
        self.strip = pn.pane.HTML("", stylesheets=[CSS], sizing_mode="stretch_width")
        self.bars = pn.pane.HTML("", stylesheets=[CSS], sizing_mode="stretch_width")
        self.aside = pn.pane.HTML("", stylesheets=[CSS], width=340)
        self.spacer = pn.Spacer(width=28)
        self.change_btn = pn.widgets.Button(name="Change directory…", button_type="primary", width=170,
                                            margin=(0, 10, 8, 0))
        self.download_btn = pn.widgets.Button(name="Download from MagIC…", button_type="default", width=200,
                                              margin=(0, 10, 8, 0))
        self.convert_btn = pn.widgets.Button(name="Convert files…", button_type="default", width=150,
                                             margin=(0, 10, 8, 0))
        self.metadata_btn = pn.widgets.Button(name="Metadata…", button_type="default", width=120,
                                              margin=(0, 10, 8, 0))
        self.upload_btn = pn.widgets.Button(name="Upload…", button_type="default", width=110,
                                            margin=(0, 10, 8, 0))
        self.validation_btn = pn.widgets.Button(name="Validation…", button_type="default", width=120,
                                                margin=(0, 10, 8, 0))
        self.inspect_btn = pn.widgets.Button(name="Inspect…", button_type="default", width=110,
                                             margin=(0, 10, 8, 0))
        self.start_btn = pn.widgets.Button(name="Start page", button_type="light", width=100, margin=(0, 10, 8, 0))
        self.start_btn.on_click(lambda e: self.go_start())
        self.fresh_btn = pn.widgets.Button(name="Start a fresh copy", button_type="warning", width=200,
                                           margin=(4, 10, 0, 10), visible=False)
        self.fresh_btn.on_click(lambda e: self.start_fresh())
        # a study an earlier build worked on in a copy: its work can be brought into the study
        self.bring_btn = pn.widgets.Button(name="Bring the copy's work into the study", button_type="warning",
                                           width=300, margin=(4, 10, 0, 10), visible=False)
        self.bring_btn.on_click(lambda e: self.bring_over())
        self.start = pn.Column(self.start_heading, pn.GridBox(*shown, ncols=2, sizing_mode="stretch_width"),
                               self.recent_pane, sizing_mode="stretch_width")
        self.work = pn.Column(
            # the buttons in a row under the name and path that wraps in a narrow window: beside the name
            # they held the page (the start page too, which shares its column) 1160 px wide
            self.heading, self.ref,
            pn.FlexBox(self.convert_btn, self.metadata_btn, self.upload_btn, self.validation_btn,
                       self.inspect_btn, self.download_btn, self.change_btn, self.start_btn, margin=(14, 0, 0, 10)),
            self.fresh_btn, self.bring_btn, self.facts, self.strip,
            pn.Row(self.bars, self.spacer, self.aside, sizing_mode="stretch_width", margin=(28, 0, 0, 0)),
            sizing_mode="stretch_width")
        session.param.watch(lambda e: self.refresh(), "directory")
        self.refresh()

    def open_example(self) -> bool:
        """Open the shipped example; it is not remembered as a recent directory."""
        path = datasets.example_dir(EXAMPLE_NAME)
        if not path:
            self.s.status = f"the {EXAMPLE_NAME} example is not installed with this copy of PmagPy"
            return False
        if self.s.load(path, remember=False):
            _set_url(path)
            return True
        return False

    def go_start(self) -> None:
        self.s.start()
        _set_url("")

    def start_fresh(self) -> bool:
        """Set the working copy aside (renamed with today's date, nothing in it lost) and open its study
        again, which makes a new copy of the study as it is now."""
        try:
            source = datasets.set_copy_aside(self.s.directory)
        except OSError as exc:
            self.s.status = f"Could not set the working copy aside: {exc}"
            return False
        if self.s.load(source):
            _set_url(source)
            return True
        return False

    def bring_over(self) -> bool:
        """Bring the earlier working copy's work into the study (its own files backed up first), set the
        copy aside, and open the study, where every application now works."""
        copy = datasets.earlier_copy(self.s.directory)
        if not copy:
            return False
        try:
            source, names = datasets.bring_over(copy)
        except OSError as exc:
            self.s.status = f"Could not bring the working copy's work over: {exc}"
            return False
        if self.s.load(source):
            _set_url(source)
            self.s.status = (f"brought {len(names)} file{'s' if len(names) != 1 else ''} from the earlier working copy "
                             f"into {shorten_home(source)}" if names else
                             f"the earlier working copy had nothing new; now working in {shorten_home(source)}")
            return True
        return False

    def refresh(self) -> None:
        with LayoutHold.batch():        # visibility, button styles, texts: one layout of the page
            self.start.visible = self.s.landing
            self.work.visible = not self.s.landing
            if self.s.landing:
                self.recent_pane.object = recent_html(self.s.recent())
                return
            inv = self.s.inventory
            self.heading.object = title_html(inv)
            self.ref.object = ref_html(inv)
            earlier = bool(datasets.earlier_copy(inv.directory))
            self.bring_btn.visible = earlier
            self.fresh_btn.visible = (not earlier and bool(datasets.stale_copy_note(inv.directory))
                                      and datasets.can_start_fresh(inv.directory))
            self.facts.object = facts_html(inv)
            self.strip.object = strip_html(inv, self.edition)
            self.bars.object = bars_html(inv, self.applications)
            self.aside.object = aside_html(inv)
            self.aside.visible = self.spacer.visible = bool(self.aside.object)     # no column when there is nothing to put in it
            # The next thing to do is the primary button: download into an empty directory, convert when it
            # holds lab files and no tables, fill the metadata when the tables have gaps, otherwise pick a directory.
            upload_due = not inv.uploads or bool(upload_out_of_date(inv))
            self.change_btn.button_type = "primary" if inv.is_magic and not inv.gaps and not upload_due else "default"
            self.upload_btn.button_type = "primary" if inv.is_magic and not inv.gaps and upload_due else "default"
            self.download_btn.button_type = "primary" if inv.is_empty else "default"
            self.convert_btn.button_type = "primary" if (inv.files or inv.has_level_tables) and not inv.is_magic else "default"
            self.convert_btn.visible = not inv.is_empty and not (inv.is_magic_2_5 and not inv.files)
            self.metadata_btn.button_type = "primary" if inv.is_magic and inv.gaps else "default"
            self.metadata_btn.visible = inv.is_magic and self.edition.has_page("metadata")
            self.upload_btn.visible = inv.is_magic and self.edition.has_page("upload")
            self.validation_btn.visible = inv.is_magic and self.edition.has_page("validation")
            self.inspect_btn.visible = inv.is_magic and "measurements" in inv.tables and self.edition.has_page("inspect")
            self.download_btn.visible = self.edition.has_page("download")

    def panel(self) -> pn.Column:
        return pn.Column(self.start, self.work, sizing_mode="stretch_width", max_width=1100, margin=(18, 40, 40, 40),
                         styles={"min-width": "0"})


def _set_url(directory: str) -> None:
    """Put the open directory on the browser's URL (``?dir=``), or clear it, so a reload comes back to the same page."""
    location = runtime.location()
    if location is not None:
        location.search = f"?dir={quote(directory)}" if directory else ""


# ----- opening a different directory -----------------------------------------------------


def open_directory(session: HubSession, chooser_stub: str = "") -> DirectoryChooser:
    """The "Change directory…" dialog: the toolkit's chooser, told that any existing directory will do.

    Home is where a directory with nothing in it starts its life, so there is no
    ``measurements.txt`` requirement here; the analysis applications keep theirs.
    """
    return DirectoryChooser(session, recent_file=session.recent_file, chooser_stub=chooser_stub,
                            title="Open a directory", require_measurements=False,
                            note="A MagIC directory, a folder of files to convert, or an empty folder for a new study.")
