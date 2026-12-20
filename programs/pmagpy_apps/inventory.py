"""
What is in a directory, said the way the Home page says it.

An :class:`Inventory` is a UI-free description of one directory: which MagIC
tables it holds and how long they are, how many locations, sites, samples,
specimens and measurements, which kinds of experiment the measurements record,
what the contribution is, how far analysis has got, where the metadata has
gaps — and, for a directory that holds no MagIC tables yet, which files are
there and what format they look like. MagIC 2.5 tables are not read: they are
only noticed (``Inventory.magic_2_5``), so that Home can say what to do with them. Everything on Home is read from it, and
so can a notebook::

    from pmagpy_apps.inventory import take_inventory
    inv = take_inventory("data_files/3_0/McMurdo")
    inv.counts["specimens"], [k.label for k in inv.kinds]

Nothing here imports Panel. It knows the MagIC 3 tables and the ``LP-``
method codes; it does not know any science.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

import pandas as pd

from pmagpy_app_magic_tools.convert_registry import CONVERSION_LOG, FORMATS, conversion_sources, read_conversions, recognise_files
from pmagpy_app_magic_tools.magic_project import is_magic_2_5_file
from pmagpy_app_magic_tools.magic_upload import is_upload_file
from pmagpy_panel import datasets

# MagIC 3 tables in the order Home lists them; contribution is read but not listed
TABLES = ("measurements", "specimens", "samples", "sites", "locations", "ages", "criteria", "images", "contribution")
LISTED_TABLES = TABLES[:-1]

# the columns the inventory needs from each table — nothing else is read, so a
# multi-million-row measurements file costs only its method codes
COLUMNS = {
    "measurements": ["specimen", "experiment", "method_codes", "meas_temp"],
    "specimens": ["specimen", "sample", "dir_dec", "int_abs", "method_codes", "aniso_s", "aniso_type"],
    "samples": ["sample", "site", "azimuth", "dip"],
    "sites": ["site", "location", "lat", "lon", "age", "age_low", "age_high", "lithologies", "dir_dec", "int_abs"],
    "locations": ["location", "lat_n", "lat_s", "lon_e", "lon_w"],
    "ages": ["site", "age", "age_low", "age_high"],
    "contribution": ["id", "reference", "contributor", "author", "data_model_version"],
    "criteria": [],
    "images": [],
}


@dataclass
class Table:
    """One MagIC table file: its name, path and length."""
    name: str
    path: str
    rows: int


@dataclass
class Kind:
    """A kind of experiment found in the measurements, e.g. demagnetization.

    Attributes:
        key: what the application registry matches on ("demag", "pi", "hys", ...).
        label: the word for it on the page.
        specimens: how many specimens have this kind of experiment.
        details: the variants seen, in the vocabulary of the method codes
            ("AF", "thermal"; "IZZI", "ZI").
    """
    key: str
    label: str
    specimens: int
    details: List[str] = field(default_factory=list)

    @property
    def detail(self) -> str:
        return ", ".join(self.details)


@dataclass
class Gap:
    """A piece of metadata missing from `n` rows: ``Gap("site coordinates", 1)``."""
    label: str
    n: int


@dataclass
class FileRole:
    """A file that is not a MagIC table, and what it looks like."""
    name: str
    role: str = ""


@dataclass
class Inventory:
    directory: str
    tables: Dict[str, Table] = field(default_factory=dict)
    counts: Dict[str, int] = field(default_factory=dict)          # locations, sites, samples, specimens, measurements
    kinds: List[Kind] = field(default_factory=list)
    contribution: Dict[str, str] = field(default_factory=dict)    # id, reference, contributor
    analysis: Dict[str, int] = field(default_factory=dict)        # specimens_interpreted, site_means, site_intensities
    gaps: List[Gap] = field(default_factory=list)                 # largest first
    files: List[FileRole] = field(default_factory=list)           # everything that is not a MagIC table
    magic_2_5: List[str] = field(default_factory=list)            # MagIC 2.5 tables and contribution files, not read
    uploads: List[str] = field(default_factory=list)              # upload files built from the tables, newest first
    conversions: List[dict] = field(default_factory=list)         # the log entries that account for the tables, oldest first
    unsupported: Dict[str, str] = field(default_factory=dict)     # kind key -> why no application can open it yet
    folders: int = 0
    format_key: str = ""                                          # a convert_registry key, "magic", or ""
    format_guess: str = ""                                        # its label: "CIT", "JR6 (.jr6)", "MagIC contribution file", or ""
    format_certain: bool = False                                  # recognised without doubt: Convert preselects it
    error: str = ""

    @property
    def name(self) -> str:
        # a working copy's folder is fingerprinted (McMurdo-1a2b3c4d); the study is McMurdo
        return datasets.study_name(self.directory)

    @property
    def is_magic(self) -> bool:
        """Holds a measurements table: the analysis applications can open it."""
        return "measurements" in self.tables

    @property
    def is_study(self) -> bool:
        """Holds what the applications and the Plot step open: measurements, or anisotropy tensors in the
        specimens table without them (converted from .s files or a Kappabridge), which Anisotropy reads."""
        return self.is_magic or ("specimens" in self.tables and self.has("aniso"))

    @property
    def is_magic_2_5(self) -> bool:
        """MagIC 2.5 tables (or a 2.5 contribution file) and no MagIC 3 tables: nothing here PmagPy reads,
        and MagIC's upgrade tool is the way on."""
        return bool(self.magic_2_5) and not self.tables

    @property
    def has_level_tables(self) -> bool:
        """Specimens, samples, sites or locations without measurements yet — a field notebook or a
        sample list converted before the lab files."""
        return not self.is_magic and any(t in self.tables for t in ("specimens", "samples", "sites", "locations"))

    @property
    def lab_files(self) -> List[FileRole]:
        """The recognised files that would add measurements — not a field notebook or sample list that
        (in a directory with level tables) is what the tables came from."""
        fmt = FORMATS.get(self.format_key)
        if fmt is None or "measurements" not in fmt.outputs:
            return []
        return [f for f in self.files if f.role]

    @property
    def source_files(self) -> List[str]:
        """The files the conversion log says the tables came from, in the order they were converted."""
        seen: List[str] = []
        for entry in self.conversions:
            for name in entry.get("files", []):
                if name not in seen:
                    seen.append(name)
        return seen

    @property
    def is_empty(self) -> bool:
        """No files at all (folders do not count: a directory of directories is still empty)."""
        return not self.tables and not self.files and not self.magic_2_5

    def kind(self, key: str) -> Optional[Kind]:
        return next((k for k in self.kinds if k.key == key), None)

    def has(self, *keys: str) -> bool:
        return any(self.kind(k) is not None for k in keys)


# ----- experiment kinds from method codes ---------------------------------------

# (key, label, prefixes that mark it, {code prefix: the word for that variant}): each matched on its own
KIND_RULES = [
    ("demag", "Demagnetization", ("LP-DIR-",),
     {"LP-DIR-AF": "AF", "LP-DIR-T": "thermal", "LP-DIR-M": "microwave", "LP-DIR-CHEM": "chemical"}),
    ("pi", "Paleointensity", ("LP-PI",),
     {"LP-PI-BT-IZZI": "IZZI", "LP-PI-TRM-ZI": "ZI", "LP-PI-ZI": "ZI", "LP-PI-TRM-IZ": "IZ", "LP-PI-IZ": "IZ",
      "LP-PI-II": "Thellier–Thellier", "LP-PI-TRM-II": "Thellier–Thellier", "LP-PI-M": "microwave",
      "LP-PI-AFAF": "Shaw", "LP-PI-MULT": "multi-specimen", "LP-PI-REL": "relative", "LP-PI-PARM": "pseudo-Thellier",
      "LP-PI-TRM-PERP": "perpendicular"}),
    ("aniso", "Anisotropy", ("LP-AN-",),
     {"LP-AN-ARM": "ARM", "LP-AN-TRM": "TRM", "LP-AN-MS": "AMS", "LP-AN-IRM": "IRM"}),
]

# The rock-magnetic experiments: each experiment (one string of method codes) is one kind, the first rule it
# matches, in the order PmagPy Rock Magnetism reads them (pmagpy_rockmag.session.EXPERIMENT_TYPES), so that
# a kind it is offered for is one it opens. (key, label, codes, {code: the word for that variant}); a code
# ending in "-" is a prefix, any other is matched whole (LP-X-T in LP-X:LP-X-T:LP-X-F).
ROCK_RULES = [
    ("low_t", "Low temperature", ("LP-FC", "LP-ZFC", "LP-CW-SIRM"),
     {"LP-FC": "FC", "LP-ZFC": "ZFC", "LP-CW-SIRM": "RT-SIRM cycling"}),
    ("chi_t", "Susceptibility", ("LP-X-F", "LP-X-T"), {"LP-X-T": "vs temperature", "LP-X-F": "vs frequency"}),
    ("ms_t", "Ms–T", ("LP-MST", "LP-IMT", "LP-MW-I", "LP-MC-I"), {}),
    ("rem_t", "Remanence–T", ("LP-MRT", "LP-MW-Z", "LP-MC-Z"), {}),
    ("hys", "Hysteresis", ("LP-HYS", "LP-HYS-"), {"LP-HYS-T": "vs temperature", "LP-HYS-M": "minor loops"}),
    # a DC demagnetization of a saturation remanence (LP-IRM-DCD) is a backfield curve
    ("bcr", "Backfield", ("LP-BCR", "LP-BCR-", "LP-IRM-DCD"), {}),
    ("irm", "IRM acquisition", ("LP-IRM", "LP-IRM-AFD"), {"LP-IRM-AFD": "AF demag"}),
    ("forc", "FORC", ("LP-FORC",), {}),
]
# rock-magnetic experiments no application reads yet: named, and said to be unread (Inventory.unsupported).
# A curve measured while warming or cooling (LP-MW, LP-MC, LP-MRT) is a thermomagnetic curve above room
# temperature and a low-temperature curve below it, told apart by its meas_temp.
UNREAD_RULES = [
    ("arm", "ARM acquisition", ("LP-ARM", "LP-ARM-"), {}),
    ("lowrie", "3-axis IRM demagnetization", ("LP-IRM-3D",), {}),
    ("chi_h", "Susceptibility", ("LP-X-H", "LP-X-DC"), {"LP-X-H": "vs amplitude", "LP-X-DC": "vs DC field"}),
    ("lt_other", "Low-temperature curve", ("LP-PFC", "LP-PFC-", "LP-CW-NRM", "LP-LT", "LP-FC-IM", "LP-ZFC-IM"),
     {"LP-PFC": "PFC", "LP-CW-NRM": "RT-NRM cycling", "LP-FC-IM": "FC induced", "LP-ZFC-IM": "ZFC induced"}),
    ("thermo", "Thermomagnetic curve", ("LP-MW", "LP-MW-", "LP-MC", "LP-MC-", "LP-MRT"),
     {"LP-MW": "warming", "LP-MC": "cooling"}),
]
#: why each unread kind has no application yet
UNREAD = {
    "arm": "not read by Rock magnetism yet",
    "lowrie": "not read by Rock magnetism yet (LP-IRM-3D)",
    "chi_h": "not read by Rock magnetism yet",
    "lt_other": "Rock magnetism reads FC, ZFC and RT-SIRM cycling only (LP-FC, LP-ZFC, LP-CW-SIRM)",
    "thermo": "Rock magnetism reads these when coded in a field (LP-MST, LP-IMT, LP-MW-I, LP-MC-I) or in zero field "
              "(LP-MRT, LP-MW-Z, LP-MC-Z)",
}
#: a curve whose measurements reach above this (kelvin) is not a low-temperature one
ROOM_TEMPERATURE = 320.0
#: the order kinds are listed in
KIND_ORDER = ("demag", "pi", "hys", "bcr", "irm", "arm", "lowrie", "forc", "chi_t", "chi_h", "ms_t", "rem_t", "low_t",
              "lt_other", "thermo", "aniso")

# codes that are checks on a paleointensity experiment, not experiments of their own
PI_ANCILLARY = ("LP-PI-ALT", "LP-PI-BT-MD", "LP-PI-BT-BZF", "LP-PI-BT-PTRM")


def _matches(code: str, prefixes) -> bool:
    return any(code == p.rstrip("-") or code.startswith(p) for p in prefixes)


def _has(codes, wanted) -> bool:
    """Whether one of `codes` is one of `wanted`: whole, or by prefix for a code ending in "-"."""
    return any(c.startswith(w) if w.endswith("-") else c == w for w in wanted for c in codes)


def _details(seen, variants) -> List[str]:
    details = []
    for prefix, word in variants.items():
        if any(c == prefix or c.startswith(prefix + "-") for c in seen) and word not in details:
            details.append(word)
    return details


def _rock_kind(codes: List[str], hottest: float) -> Optional[tuple]:
    """The rock-magnetic rule an experiment's codes fall under (first match), or None."""
    for rule in ROCK_RULES + UNREAD_RULES:
        if _has(codes, rule[2]):
            if rule[0] == "thermo" and hottest == hottest and hottest <= ROOM_TEMPERATURE:   # nan: not known
                return next(r for r in UNREAD_RULES if r[0] == "lt_other")
            return rule
    return None


def experiment_kinds(measurements: pd.DataFrame) -> List[Kind]:
    """The kinds of experiment in a measurements table, from its ``LP-`` method codes (and, for a curve
    against temperature, its ``meas_temp``)."""
    if "method_codes" not in measurements or "specimen" not in measurements:
        return []
    codes = measurements["method_codes"].fillna("").astype(str)
    # a table has tens of thousands of rows but only a few dozen distinct code
    # strings: each is split and matched once, and the rows follow by lookup
    distinct = {text: [c.strip() for c in text.split(":") if c.strip()] for text in codes.unique()}
    found = {}                     # key -> (label, code strings, codes seen, variants)
    for key, label, prefixes, variants in KIND_RULES:
        matched = {text: [c for c in cs if _matches(c, prefixes)] for text, cs in distinct.items()}
        hits = {text for text, cs in matched.items() if cs}
        if hits:
            found[key] = (label, hits, set(c for text in hits for c in matched[text]), variants)
    if "meas_temp" in measurements:
        hottest = pd.to_numeric(measurements["meas_temp"], errors="coerce").groupby(codes).max().to_dict()
    else:
        hottest = {}
    for text, cs in distinct.items():
        rule = _rock_kind(cs, hottest.get(text, float("nan")))
        if rule is None:
            continue
        key, label, _, variants = rule
        _, hits, seen, _ = found.setdefault(key, (label, set(), set(), variants))
        hits.add(text)
        seen.update(cs)
    kinds = []
    for key in KIND_ORDER:
        if key not in found:
            continue
        label, hits, seen, variants = found[key]
        n = measurements.loc[codes.isin(hits), "specimen"].nunique()
        if key == "pi" and any(c.startswith("LP-PI-TRM") or c in ("LP-PI-II", "LP-PI-ZI", "LP-PI-IZ", "LP-PI-BT-IZZI")
                               for c in seen):
            label = "Thellier"
        kinds.append(Kind(key, label, int(n), _details(seen, variants)))
    return kinds


def tensor_kind(specimens: Optional[pd.DataFrame]) -> Optional[Kind]:
    """The anisotropy kind a specimens table gives: specimens with a tensor (``aniso_s``), by ``aniso_type``.

    Tensors are what the Anisotropy application opens — they arrive from a
    Kappabridge converter (no measurements at all) or from ``aarm_magic``/
    ``atrm_magic`` (which the measurements' ``LP-AN-`` codes already announce).
    """
    if specimens is None or "aniso_s" not in specimens or "specimen" not in specimens:
        return None
    rows = specimens[specimens["aniso_s"].notna() & (specimens["aniso_s"].astype(str).str.strip() != "")]
    if not len(rows):
        return None
    details = [str(t) for t in rows["aniso_type"].dropna().unique()] if "aniso_type" in rows else []
    return Kind("aniso", "Anisotropy", int(rows["specimen"].nunique()), details)


# ----- reading -------------------------------------------------------------------

def _read_table(path: str, wanted) -> Optional[pd.DataFrame]:
    """A MagIC 3 table (``tab<TAB>name`` on line 1, header on line 2), only the wanted columns."""
    import io
    from pmagpy_app_magic_tools.magic_project import decode_table_text
    with open(path, "rb") as fh:
        text, _ = decode_table_text(fh.read())        # UTF-8, or the Windows code page Excel saves in
    lines = text.split("\n", 2)
    if not lines[0].startswith("tab") or len(lines) < 2:
        return None
    header = lines[1].rstrip("\r").split("\t")
    usecols = [c for c in wanted if c in header] if wanted else []
    if wanted and not usecols:
        usecols = [header[0]]
    return pd.read_csv(io.StringIO(text), sep="\t", header=1, usecols=usecols or None, low_memory=False,
                       dtype=str if not wanted else None)


def _missing(df: pd.DataFrame, key: str, columns) -> int:
    """How many distinct `key` values have no value in any of `columns`."""
    if df is None or key not in df or not len(df):
        return 0
    present = [c for c in columns if c in df]
    if not present:
        return int(df[key].nunique())
    has_value = df[present].notna().any(axis=1)
    filled = set(df.loc[has_value, key].dropna())
    return int(len(set(df[key].dropna()) - filled))


def _guess_format(names: List[str], directory: str) -> Tuple[str, str, Dict[str, str], bool]:
    """The registry's guess for a directory: (format key, label for the page, role per file, certain).

    A MagIC contribution file is not a conversion format but is recognised here
    so Home can say what it is.
    """
    key, roles, certain = recognise_files(names, directory)
    if key == "magic":
        return key, "MagIC contribution file", roles, certain
    if key in FORMATS:
        return key, FORMATS[key].label, roles, certain
    return "", "", roles, False


def take_inventory(directory: str) -> Inventory:
    """Read what Home needs to know about `directory`. Never raises; see ``Inventory.error``."""
    directory = os.path.abspath(os.path.expanduser(directory))
    inv = Inventory(directory=directory)
    if not os.path.isdir(directory):
        inv.error = f"{directory} is not a directory"
        return inv
    try:
        names = sorted(n for n in os.listdir(directory) if not n.startswith("."))
    except OSError as e:
        inv.error = str(e)
        return inv

    frames: Dict[str, pd.DataFrame] = {}
    others = []
    for n in names:
        stem, ext = os.path.splitext(n)
        path = os.path.join(directory, n)
        if n == CONVERSION_LOG:
            inv.conversions = conversion_sources(read_conversions(directory))
        elif ext == ".txt" and stem in TABLES and os.path.isfile(path):
            try:
                df = _read_table(path, COLUMNS[stem])
            except (OSError, ValueError, pd.errors.ParserError) as e:
                inv.error = f"{n}: {e}"
                df = None
            if df is None:
                others.append(n)
                continue
            frames[stem] = df
            inv.tables[stem] = Table(stem, path, len(df))
        elif os.path.isfile(path):
            others.append(n)

    inv.folders = sum(os.path.isdir(os.path.join(directory, n)) for n in names)
    # MagIC 2.5 tables are not lab files to convert, nor tables to read: beside MagIC 3 tables they are passed over
    inv.magic_2_5 = [n for n in others if n.lower().endswith(".txt") and is_magic_2_5_file(os.path.join(directory, n))]
    others = [n for n in others if n not in inv.magic_2_5]
    if "measurements" in inv.tables:
        # a contribution file beside the tables is the upload file they were compiled into, not lab files to convert
        inv.uploads = sorted((n for n in others if n.endswith(".txt") and is_upload_file(os.path.join(directory, n))),
                             key=lambda n: -os.path.getmtime(os.path.join(directory, n)))
        others = [n for n in others if n not in inv.uploads]
    inv.format_key, inv.format_guess, roles, inv.format_certain = _guess_format(others, directory)
    inv.files = [FileRole(n, roles.get(n, "")) for n in others]
    if not frames:
        return inv

    def nunique(table, column):
        df = frames.get(table)
        return int(df[column].dropna().nunique()) if df is not None and column in df else 0

    m = frames.get("measurements")
    inv.counts = {
        "locations": nunique("locations", "location") or nunique("sites", "location"),
        "sites": nunique("sites", "site") or nunique("samples", "site"),
        "samples": nunique("samples", "sample") or nunique("specimens", "sample"),
        "specimens": nunique("measurements", "specimen") or nunique("specimens", "specimen"),
        "measurements": len(m) if m is not None else 0,
    }
    if m is not None:
        inv.kinds = experiment_kinds(m)
        inv.unsupported.update({k.key: UNREAD[k.key] for k in inv.kinds if k.key in UNREAD})
        if any(k.key == "pi" for k in inv.kinds):
            # the test PmagPy Intensity refuses a study by: microwave-only, or ARM-based, paleointensity
            from pmagpy.paleointensity import unsupported_reason
            reason = unsupported_reason(m)
            if reason:
                inv.unsupported["pi"] = reason
    tensors = tensor_kind(frames.get("specimens"))
    if tensors is not None:                      # tensors in specimens.txt count whether or not measurements announce them
        inv.kinds = [k for k in inv.kinds if k.key != "aniso"] + [tensors]

    c = frames.get("contribution")
    if c is not None and len(c):
        row = c.iloc[0]
        for col, key in (("id", "id"), ("reference", "reference"), ("contributor", "contributor"), ("author", "author")):
            if col in c and pd.notna(row[col]):
                inv.contribution[key] = str(row[col]).strip()
        if "id" in inv.contribution:
            inv.contribution["id"] = inv.contribution["id"].split(".")[0]      # pandas reads 13436 as 13436.0

    s, si = frames.get("specimens"), frames.get("sites")
    interpreted = [c for c in ("dir_dec", "int_abs") if s is not None and c in s]
    inv.analysis = {
        "specimens_interpreted": int(s[s[interpreted].notna().any(axis=1)]["specimen"].nunique()) if interpreted else 0,
        "specimen_intensities": int(s.dropna(subset=["int_abs"])["specimen"].nunique()) if s is not None and "int_abs" in s else 0,
        "site_means": int(si.dropna(subset=["dir_dec"])["site"].nunique()) if si is not None and "dir_dec" in si else 0,
        "site_intensities": int(si.dropna(subset=["int_abs"])["site"].nunique()) if si is not None and "int_abs" in si else 0,
    }

    # metadata gaps, against what the analysis applications and an upload need
    gaps = []
    if si is not None:
        gaps.append(Gap("site coordinates", _missing(si, "site", ["lat", "lon"])))
        dated = set()
        if any(c in si for c in ("age", "age_low", "age_high")):
            dated |= set(si.loc[si[[c for c in ("age", "age_low", "age_high") if c in si]].notna().any(axis=1), "site"].dropna())
        ages = frames.get("ages")
        if ages is not None and "site" in ages:
            dated |= set(ages["site"].dropna())
        gaps.append(Gap("site ages", int(len(set(si["site"].dropna()) - dated))))
        gaps.append(Gap("site lithologies", _missing(si, "site", ["lithologies"])))
    sa = frames.get("samples")
    oriented = {k.key for k in inv.kinds} & {"demag", "pi", "aniso"} or m is None
    if sa is not None and oriented:                                     # a rock-magnetic study has nothing to orient
        gaps.append(Gap("sample orientations", _missing(sa, "sample", ["azimuth", "dip"])))
    lo = frames.get("locations")
    if lo is not None:
        gaps.append(Gap("location bounds", _missing(lo, "location", ["lat_n", "lat_s", "lon_e", "lon_w"])))
    inv.gaps = sorted((g for g in gaps if g.n), key=lambda g: -g.n)
    return inv
