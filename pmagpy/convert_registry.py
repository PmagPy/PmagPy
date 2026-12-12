"""
The conversion registry: every instrument-file converter, described once.

``convert_2_magic`` holds the converters; each one has its own keyword names for
the same ideas (``mag_file`` / ``magfile`` / ``agm_file``; ``location`` /
``locname``; ``samp_con`` / ``sample_naming_con``; ``phi`` / ``labfield_phi``)
and prints what it does instead of returning it. This module describes the
converters in one vocabulary — a :class:`Format` with the :class:`Field`\\ s a
user must fill in and a map from those canonical names to the function's own —
so that a form can be generated from the description, a script can call
:func:`convert_files` with a plain dict, and one test can iterate the registry
over the example files in ``data_files/convert_2_magic``.

Nothing here imports a UI. Usable from a notebook::

    from pmagpy import convert_registry as reg
    result = reg.convert_files(reg.FORMATS["sio"], ["sio_af_example.dat"],
                               {"codelist": ["AF"], "location": "Hawaii", "specnum": 1},
                               dir_path="my_study")
    print(result.message); print(result.log)

Each file is converted on its own into a scratch directory and the tables are
then combined into ``dir_path`` — so many CIT or PMD files become one
``measurements.txt`` — replacing what is there, or adding to it with ``append``.

The registry is where new instruments join: a converter for a Lakeshore VSM, a
MicroMag 3900 or a Kappabridge export is a function in ``convert_2_magic`` that
takes a file, an output directory and named output tables, plus one
:class:`Format` here with an example file under ``data_files`` — the tests then
run it with everything else. Nothing in the registry assumes demagnetization
data; a format may write measurements only (``mini``, the IODP measurement
converters) or no measurements at all (``iodp_samples``), and the field
notebook formats (``orient``, ``azdip``) write the samples and sites the
measurements will later hang from.
"""
from __future__ import annotations

import contextlib
import importlib
import inspect
import io
import json
import os
import re
import shutil
import tempfile
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Callable, Dict, List, Optional, Sequence, Tuple

import pandas as pd

from pmagpy import convert_2_magic as convert

MAGIC_TABLES = ("measurements", "specimens", "samples", "sites", "locations", "ages", "criteria", "images")
#: the record, beside the tables, of the conversions that wrote them (see :func:`record_conversion`)
CONVERSION_LOG = "pmagpy_conversions.json"
#: the name of a folder a fresh set of tables goes to inside its lab folder (:func:`dated_folder`)
DATED_FOLDER = re.compile(r"MagIC_\d{4}-\d{2}-\d{2}(-\d+)?")


class Deferred:
    """A converter in a module too heavy to import when the registry loads.

    ``ipmag`` brings all of matplotlib.pyplot with it, which every application
    importing the registry would then pay for at start-up; the field-notebook
    converters live there. The module is imported the first time the function
    is called or its signature is asked for.
    """

    def __init__(self, module: str, name: str):
        self.module, self.name = module, name

    @property
    def target(self) -> Callable:
        return getattr(importlib.import_module(self.module), self.name)

    @property
    def __signature__(self) -> inspect.Signature:
        return inspect.signature(self.target)

    def __call__(self, *args, **kwargs):
        return self.target(*args, **kwargs)

    def __repr__(self) -> str:
        return f"{self.module}.{self.name}"


# ----- describing a converter ----------------------------------------------------------


@dataclass(frozen=True)
class Field:
    """One thing a converter needs to be told.

    Attributes:
        name: canonical name — the same idea has the same name in every format
            (``location``, ``samp_con``, ``specnum``, ``labfield`` …).
        kind: ``text`` | ``int`` | ``float`` | ``bool`` | ``choice`` | ``codes`` | ``naming``.
            ``naming`` is the sample-naming convention: a code from
            :data:`NAMING_CONVENTIONS`, with ``-Z`` appended for codes 4 and 7.
            ``codes`` is several of ``choices`` at once; the converter gets them
            colon-joined (``"AF:T"``).
        label: what the form calls it.
        help: one sentence for the form; the converter's docstring says the rest.
        default: passed when the user leaves the field alone.
        required: the form insists on a value.
        choices: for ``choice`` — ``(value, label)`` pairs. A ``bool`` may give
            two, ``(True, label)`` and ``(False, label)``, when the form should
            spell out both ways rather than show one checkbox. For ``naming``,
            choices offered before the sample-naming conventions.
        vocabulary: ``"table.column"`` of the MagIC data model: a ``choice`` or
            ``codes`` field offers the controlled vocabulary of that column
            (after any ``choices``), read when the form is built.
    """
    name: str
    kind: str
    label: str
    help: str = ""
    default: object = None
    required: bool = False
    choices: tuple = ()
    vocabulary: str = ""


@dataclass(frozen=True)
class Format:
    """A converter, described.

    Attributes:
        key: short id (``sio``); also the key in :data:`FORMATS`.
        label: the name a lab knows the format by.
        function: the ``convert_2_magic`` function.
        fields: what the form asks, in order; only what this converter uses.
        kwargs: canonical field name → this function's keyword, where they differ.
        file_kw: the keyword the input file (or directory) goes to.
        input_dir_kw: the keyword for the directory the input is read from ('' when
            the function has none — then the file is passed as a full path).
        output_dir_kw: the keyword for the directory the tables are written to.
        outputs: MagIC table → the keyword naming that table's output file, or None
            when the converter writes it under its fixed name.
        fixed: keywords always passed, whatever the user says.
        extensions: lower-case file extensions the format's files usually have —
            for guessing a format from a directory and for offering its files.
        takes_directory: the converter reads a whole directory, not files (``tdt``, ``livdb``).
        needs: MagIC table → keyword: tables that must already be in the MagIC
            directory, passed to the converter by path (the IODP measurement
            converters read the ``specimens.txt`` made from the LIMS sample file).
        prepare: turns the canonical values into extra keyword arguments when a
            plain rename will not do (``generic``'s naming lists).
        replaces: tables in which this format's rows *replace* the rows already
            naming the same sample or site when the tables are combined — the
            placeholder a measurement converter wrote for a sample (azimuth 90,
            dip -90, ``SO-MAG``) gives way to what the field notebook says, however
            many rows the notebook writes for it (one per orientation method).
            Measurement converters leave this empty: they know nothing another
            file should yield to. See :func:`_replace_by_name`.
        examples: paths under ``data_files`` that must convert, each
            ``(relative path, {canonical values})``; the registry's tests run them.
        notes: a line for the form about the format or the files it wants beside the input.
        together: the chosen files go to one call of the converter, as a list: they
            are one study (a site may span files, one location holds them all).
        finish_fields: what the form also asks for ``finish`` (not passed to the converter).
        finish: run on the combined tables before they are written, as
            ``finish(directory, values)``; returns lines for the log. The
            directory holds every table the conversion writes.
    """
    key: str
    label: str
    function: Callable
    fields: Tuple[Field, ...]
    kwargs: Dict[str, str] = field(default_factory=dict)
    file_kw: str = "mag_file"
    input_dir_kw: str = "input_dir_path"
    output_dir_kw: str = "dir_path"
    outputs: Dict[str, str] = field(default_factory=lambda: {
        "measurements": "meas_file", "specimens": "spec_file", "samples": "samp_file",
        "sites": "site_file", "locations": "loc_file"})
    fixed: Dict[str, object] = field(default_factory=dict)
    extensions: Tuple[str, ...] = ()
    takes_directory: bool = False
    needs: Dict[str, str] = field(default_factory=dict)
    prepare: Optional[Callable[[dict], dict]] = None
    replaces: Tuple[str, ...] = ()
    examples: Tuple[Tuple[str, dict], ...] = ()
    notes: str = ""
    together: bool = False
    finish_fields: Tuple[Field, ...] = ()
    finish: Optional[Callable[[str, dict], List[str]]] = None

    def keyword(self, name: str) -> str:
        return self.kwargs.get(name, name)

    def accepts(self, filename: str) -> bool:
        """Whether a file name looks like one of this format's, by extension (any file when none are listed)."""
        if not self.extensions:
            return True
        return filename.lower().endswith(self.extensions)


@dataclass
class ConversionResult:
    """What one conversion did."""
    ok: bool
    message: str                                   # one line for a status bar
    log: str = ""                                  # everything the converters printed
    tables: Dict[str, int] = field(default_factory=dict)      # table name → rows written
    failed: List[Tuple[str, str]] = field(default_factory=list)   # (file, reason)
    removed: List[str] = field(default_factory=list)          # tables a replace removed (kept in the backup)


# ----- the shared fields ------------------------------------------------------------------

NAMING_CONVENTIONS = (
    ("1", "XXXXY — site XXXX, one-character sample Y (TG001a)"),
    ("2", "XXXX-YY — site and sample split at a dash"),
    ("3", "XXXX.YY — site and sample split at a dot"),
    ("4", "XXXX[YYY] — the sample is the last Z characters"),
    ("5", "site name = sample name"),
    ("7", "[XXX]YYY — the site is the first Z characters"),
)

LOCATION = Field("location", "text", "Location name", "The MagIC location these sites belong to.", default="unknown")
SAMP_CON = Field("samp_con", "naming", "Sample naming convention",
                 "How the site name is read from the sample name.", default="1")
SPECNUM = Field("specnum", "int", "Specimen characters",
                "Characters at the end of a specimen name that are not part of the sample name (0: specimen = sample).",
                default=0)
JR6_SPECNUM = Field("specnum", "int", "Specimen characters", SPECNUM.help + " Specimens grouped into one "
                    "sample must have the same orientation: if they do not, the conversion stops and names them.",
                    default=0)
LAT = Field("lat", "float", "Latitude", "Of the sites, in decimal degrees; leave blank to fill in later.")
LON = Field("lon", "float", "Longitude", "Of the sites, in decimal degrees, east positive.")
REPLICATES = ((True, "Keep replicate measurements"), (False, "Average replicate measurements"))
# Measurements are brought in as they are in the file: replicates are kept unless the analyst
# chooses to average them
NOAVE = Field("noave", "bool", "Replicate measurements", "Repeated measurements at the same step: kept as separate "
              "rows (the default, so every measurement in the file is brought in), or averaged into one.",
              default=True, choices=REPLICATES)
USER = Field("user", "text", "Analyst", "Goes in the analysts column.")
LABFIELD = Field("labfield", "float", "Lab field (μT)", "DC field of the paleointensity or ARM steps; 0 for none.",
                 default=0)
PHI = Field("phi", "float", "Lab field declination", "In specimen coordinates.", default=0)
THETA = Field("theta", "float", "Lab field inclination", "In specimen coordinates.", default=0)
PEAKFIELD = Field("peakfield", "float", "Peak AF field (mT)", "For ARM acquisition steps.", default=0)
INSTRUMENT = Field("instrument", "text", "Instrument", "Name of the magnetometer, for the instrument_codes column.")
VOLUME = Field("volume", "float", "Specimen volume (cm³)", "Used to turn moment into magnetization.", default=12)
METH_CODE = Field("meth_code", "choice", "Experiment", "The lab protocol, when the file does not say.",
                  default="LP-NO", choices=(("LP-NO", "not specified"), ("LP-DIR-AF", "AF demagnetization"),
                                            ("LP-DIR-T", "thermal demagnetization")))
TIMEZONE = Field("timezone", "text", "Time zone", "Of the measurement timestamps (e.g. US/Pacific).", default="UTC")

DEMAG_BLOCK = (LOCATION, SAMP_CON, SPECNUM, LAT, LON, NOAVE, USER)


# ----- running one -----------------------------------------------------------------------


def naming_code(value) -> str:
    """The ``samp_con`` string a converter wants from a form value: '1', '4-2', '7-3' …"""
    value = str(value or "1").strip()
    if value in ("4", "7"):
        raise ValueError(f"naming convention {value} needs the number of characters: '{value}-Z'")
    return value


def build_kwargs(fmt: Format, values: dict, input_path: str, out_dir: str, magic_dir: str = "") -> dict:
    """The keyword arguments for one call of ``fmt.function``.

    Only values the converter has a keyword for are passed, under the converter's own
    names; ``values`` may hold more (a form's whole dict) without harm, and a field left
    out takes its registry default, so a script and the form get the same conversion.
    ``magic_dir`` is where the tables a format ``needs`` are read from (``out_dir`` when
    not given).
    """
    params = inspect.signature(fmt.function).parameters
    kwargs = dict(fmt.fixed)
    for f in fmt.fields:
        value = values.get(f.name)
        if value in (None, "", [], ()):
            value = f.default
        if value in (None, "", [], ()):
            continue
        if f.kind == "naming":
            value = naming_code(value)
        elif f.kind == "int":
            value = int(value)
        elif f.kind == "float":
            value = float(value)
        elif f.kind == "codes":
            value = ":".join(value) if not isinstance(value, str) else value
        kw = fmt.keyword(f.name)
        if kw in params:
            kwargs[kw] = value
    if fmt.prepare:
        kwargs.update(fmt.prepare(values))
    for table, kw in fmt.needs.items():
        kwargs[kw] = os.path.join(magic_dir or out_dir, f"{table}.txt")
    file_kw = fmt.keyword(fmt.file_kw)
    if isinstance(input_path, (list, tuple)):        # a format that takes its files together
        folders = {os.path.dirname(p) for p in input_path}
        if fmt.input_dir_kw and fmt.input_dir_kw in params and len(folders) == 1:
            kwargs[fmt.input_dir_kw] = folders.pop()
            kwargs[file_kw] = [os.path.basename(p) for p in input_path]
        else:
            kwargs[file_kw] = list(input_path)
    elif fmt.takes_directory:
        kwargs[file_kw] = input_path
    elif fmt.input_dir_kw and fmt.input_dir_kw in params:
        kwargs[fmt.input_dir_kw] = os.path.dirname(input_path)
        kwargs[file_kw] = os.path.basename(input_path)
    else:
        kwargs[file_kw] = input_path
    kwargs[fmt.output_dir_kw] = out_dir
    for table, kw in fmt.outputs.items():
        if kw in params:
            kwargs[kw] = f"{table}.txt"
    return kwargs


def run_one(fmt: Format, input_path: str, values: dict, out_dir: str, magic_dir: str = "") -> Tuple[bool, str, str]:
    """Convert one input into ``out_dir``. Returns (ok, message, log)."""
    kwargs = build_kwargs(fmt, values, input_path, out_dir, magic_dir)
    log = io.StringIO()
    try:
        with contextlib.redirect_stdout(log):
            result = fmt.function(**kwargs)
    except Exception as err:                      # the converters raise on malformed files; say which
        return False, f"{err.__class__.__name__}: {err}", log.getvalue()
    ok, message = _normalise(result)
    return ok, message, log.getvalue()


def _normalise(result) -> Tuple[bool, str]:
    """The converters return (ok, file_or_message), a bare bool, or a longer tuple."""
    if isinstance(result, tuple):
        ok = bool(result[0])
        rest = result[1] if len(result) > 1 else ""
        if rest is None:
            rest = ""
        return ok, str(rest) if not isinstance(rest, (list, tuple)) else ", ".join(map(str, rest))
    return bool(result), ""


# ----- converting a batch into a directory --------------------------------------------------


def convert_files(fmt: Format, inputs: Sequence[str], values: dict, dir_path: str,
                  append: bool = False, report: Optional[Callable[[str], None]] = None,
                  record: bool = True, magic_dir: str = "", backup: Optional[str] = None,
                  only: Optional[Sequence[str]] = None, replace: bool = False) -> ConversionResult:
    """Convert files (or one directory) with one converter and write the MagIC tables into ``dir_path``.

    Each input is converted on its own in a scratch directory; the tables are then
    combined (rows concatenated, exact duplicates dropped) into ``dir_path``'s
    ``measurements.txt``, ``specimens.txt`` … — replacing what is there, or adding
    to it when ``append`` is set. The tables are written all or nothing
    (:class:`~pmagpy.magic_project.StagedExport`): a failure part way leaves the
    directory as it was. A conversion that wrote tables is added to
    ``dir_path``'s :data:`CONVERSION_LOG` (:func:`record_conversion`), so the
    directory remembers which files its tables came from (and their size,
    modification time and checksum, so :func:`already_converted` can tell a
    file converted before from one that has changed since).

    Args:
        fmt: the format.
        inputs: paths of the files to convert (one directory for a format that
            ``takes_directory``). Relative paths are taken from ``dir_path``.
        values: canonical field name → value, as a form or a script gives them.
        dir_path: the MagIC directory the tables go to.
        append: add to the tables already in ``dir_path`` instead of replacing them.
        report: called with a line per file for a status bar.
        record: keep the conversion in the directory's log.
        magic_dir: where the tables a format ``needs`` are read from (``dir_path``
            when not given): the lab folder, when the tables go to a new folder of
            their own inside it.
        backup: a folder to keep the tables that are replaced in, as the
            applications' exports do: each one the first time it is replaced, and
            the last version every time in ``<backup>/previous/``.
        replace: the new tables are the directory's whole set (needs ``backup``,
            not ``append``): the MagIC tables already there that this conversion
            does not write (an old ``ages.txt``, ``images.txt``, ``contribution.txt``)
            are backed up and removed, and named in ``ConversionResult.removed``.
        only: for a format that ``takes_directory``, the names of the directory's
            files to convert (the new ones, when the rest are in the tables
            already): the converter reads a scratch folder holding copies of just
            those, since it would read every file in the directory.
    """
    say = report or (lambda text: None)
    dir_path = os.path.abspath(os.path.expanduser(dir_path))
    magic_dir = os.path.abspath(os.path.expanduser(magic_dir)) if magic_dir else dir_path
    inputs = [p if os.path.isabs(p) else os.path.join(dir_path, p) for p in inputs]
    if not inputs:
        return ConversionResult(False, "No files chosen.")
    if only is not None and (not fmt.takes_directory or len(inputs) != 1):
        raise ValueError(f"{fmt.label} cannot convert a few of a directory's files")
    if only is not None and not only:
        return ConversionResult(False, "No files chosen.")
    if replace and (append or not backup):
        raise ValueError("replace needs a backup, and does not append")
    missing = [t for t in fmt.needs if not os.path.exists(os.path.join(magic_dir, f"{t}.txt"))]
    if missing:
        return ConversionResult(False, f"{fmt.label} needs {', '.join(missing)}.txt in the directory first"
                                       f"{' — ' + fmt.notes if fmt.notes else '.'}")
    scratch = tempfile.mkdtemp(prefix="pmagpy_convert_")
    logs, failed, per_table = [], [], {t: [] for t in MAGIC_TABLES}
    source = inputs[0] if only is not None else ""
    try:
        if only is not None:
            picked = os.path.join(scratch, "in", os.path.basename(source.rstrip(os.sep)))
            os.makedirs(picked)
            for name in only:
                shutil.copy2(os.path.join(source, name), os.path.join(picked, name))
            inputs = [picked]
        # a format that takes its files together converts them in one call
        units = [list(inputs)] if fmt.together and only is None else inputs
        for i, path in enumerate(units):
            names = [os.path.basename(p.rstrip(os.sep)) for p in (path if isinstance(path, list) else [path])]
            name = names[0] if len(names) == 1 else f"{len(names)} files together"
            say(f"Converting {name} ({i + 1} of {len(units)}) …" if len(units) > 1 else f"Converting {name} …")
            out = os.path.join(scratch, f"{i:03d}")
            os.makedirs(out)
            ok, message, log = run_one(fmt, path, values, out, magic_dir)
            # the scratch directory is nobody's business; macOS prints it through /private, so the
            # longer spelling goes first or its tail would survive
            for prefix in sorted({out, os.path.realpath(out)}, key=len, reverse=True):
                log = log.replace(prefix + os.sep, "").replace(prefix, ".")
            if source:
                for prefix in sorted({path, os.path.realpath(path)}, key=len, reverse=True):
                    log = log.replace(prefix, source)
            logs.append(f"── {name}\n{log.rstrip()}\n" if log.strip() else f"── {name}\n")
            if not ok:
                failed.extend((n, message or "the converter reported failure") for n in names)
                continue
            produced = [os.path.join(out, f"{t}.txt") for t in MAGIC_TABLES if os.path.exists(os.path.join(out, f"{t}.txt"))]
            if not produced:
                # a directory format with none of its files there, or a file with no records: not a conversion
                failed.extend((n, "no MagIC tables were written (no data the converter could read)") for n in names)
                continue
            for written in produced:
                per_table[os.path.basename(written)[:-4]].append(written)
        if append:
            # only the tables this conversion adds to: the others (ages, criteria, a contribution's own
            # tables) are not rewritten
            for table in MAGIC_TABLES:
                existing = os.path.join(dir_path, f"{table}.txt")
                if per_table[table] and os.path.exists(existing):
                    per_table[table].insert(0, existing)
        tables, removed = {}, []
        if any(per_table.values()):
            from pmagpy.magic_project import StagedExport
            say("Combining the tables …")
            notes: List[str] = []
            with StagedExport(dir_path, backup=backup, originals=True, replace_tables=replace) as stage:
                tables = combine_tables(per_table, stage.dir, replaces=fmt.replaces, warnings=notes)
                if fmt.finish:
                    say("Finishing the tables …")
                    notes.extend(fmt.finish(stage.dir, values) or [])
                    tables = {t: _rows(os.path.join(stage.dir, f"{t}.txt")) for t in MAGIC_TABLES
                              if os.path.exists(os.path.join(stage.dir, f"{t}.txt"))}
            removed = stage.removed
            if removed:
                notes.append(f"removed, as the new tables do not have them: {', '.join(removed)}")
            for note in notes:
                say(note)
                logs.append(note)
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    n_ok = len(inputs) - len(failed)
    if n_ok == 0:
        message = f"Nothing converted: {failed[0][1]}" if len(failed) == 1 else f"None of the {len(inputs)} files converted."
        return ConversionResult(False, message, "\n".join(logs), tables, failed, removed)
    what = f"{n_ok} of {len(inputs)} files" if failed else (f"{n_ok} files" if n_ok > 1 else os.path.basename(inputs[0]))
    message = f"{what} converted · {describe_tables(tables)}" + (f" · {len(failed)} failed" if failed else "")
    result = ConversionResult(True, message, "\n".join(logs), tables, failed, removed)
    if record and tables:
        if source:
            names = [os.path.join(source, n) for n in only]
        elif fmt.takes_directory:
            names = [n if not os.path.isfile(os.path.join(inputs[0], n)) else os.path.join(inputs[0], n)
                     for n in directory_inputs(fmt, inputs[0])]
        else:
            names = [p for p in inputs if os.path.basename(p) not in {f for f, _ in failed}]
        record_conversion(dir_path, fmt.key, names, values, append=append, tables=tables,
                          failed=[f for f, _ in failed], label=fmt.label)
    return result


def _rows(path: str) -> int:
    """The number of rows of a MagIC table file."""
    return len(pd.read_csv(path, sep="\t", header=1, dtype=str, keep_default_na=False))


def directory_inputs(fmt: Format, directory: str) -> List[str]:
    """The files a directory format reads: the ones it accepts by extension (``.livdb`` and ``.csv`` for
    ``livdb``, as its converter takes them).

    When the format lists no extensions, or none match, the directory's own
    name stands for its contents.
    """
    try:
        names = sorted(n for n in os.listdir(directory) if os.path.isfile(os.path.join(directory, n)))
    except OSError:
        names = []
    if fmt.key == "livdb":
        hits = [n for n in names if n.endswith((".livdb", ".csv"))]        # as convert_2_magic.livdb reads them
    else:
        hits = [n for n in names if fmt.extensions and fmt.accepts(n)]
    return hits or [os.path.basename(os.path.abspath(directory))]


# ----- remembering what the tables came from ----------------------------------------------


def record_conversion(dir_path: str, format_key: str, files: Sequence[str], values: Optional[dict] = None,
                      append: bool = False, tables: Optional[Dict[str, int]] = None,
                      failed: Sequence[str] = (), label: str = "") -> str:
    """Append one conversion to ``dir_path``'s :data:`CONVERSION_LOG` and return the log's path.

    The log is a JSON list, oldest first; each entry has ``when`` (local time,
    ISO 8601 to the second), ``format`` (a registry key, or ``"magic"`` for an
    unpacked contribution file), ``label``, ``files`` (names relative to the
    directory; the file's own name for one kept elsewhere), ``stamps`` (per
    file that could be read: its ``size``, ``mtime`` and ``sha1``), ``values``
    (the fields the converter was given, blanks left out), ``append``,
    ``tables`` (rows written per table) and ``failed`` (the files that did
    not convert). A conversion that replaced the tables makes the earlier
    entries history rather than provenance; readers look at ``append`` to
    tell which (see :func:`conversion_sources`).

    ``files`` may be paths (absolute, or relative to ``dir_path``) or names; a
    file that is there is stamped. When the files given as paths are all in
    one folder, the entry also has ``lab_folder``: that folder, relative to
    ``dir_path`` (``"."``, or ``".."`` for tables written into a folder of their
    own inside the lab folder; see :func:`lab_folder`).
    """
    names, stamps, folders = [], {}, set()
    for item in files:
        path = item if os.path.isabs(item) else os.path.join(dir_path, item)
        name = log_name(path, dir_path) if os.path.isabs(item) else item
        names.append(name)
        stamp = file_stamp(path)
        if stamp:
            stamps[name] = stamp
            if os.path.isabs(item):
                folders.add(os.path.dirname(os.path.realpath(path)))
    entry = {
        "when": datetime.now().replace(microsecond=0).isoformat(),
        "format": format_key,
        "label": label or (FORMATS[format_key].label if format_key in FORMATS else format_key),
        "files": names,
        "stamps": stamps,
        "values": {k: v for k, v in (values or {}).items() if not (v is None or v is False or v == "" or v == [])},
        "append": bool(append),
        "tables": dict(tables or {}),
        "failed": list(failed),
    }
    if len(folders) == 1:
        entry["lab_folder"] = os.path.relpath(folders.pop(), os.path.realpath(dir_path))
    entries = read_conversions(dir_path)
    entries.append(entry)
    path = os.path.join(dir_path, CONVERSION_LOG)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(entries, fh, indent=1, default=str)
        fh.write("\n")
    return path


def dated_folder(directory: str, today: Optional[date] = None) -> str:
    """The folder a fresh set of tables goes to beside old ones: ``MagIC_<YYYY-MM-DD>``, then ``-2``, ``-3`` …"""
    stem = f"MagIC_{(today or date.today()).isoformat()}"
    name, n = stem, 1
    while os.path.exists(os.path.join(directory, name)):
        n += 1
        name = f"{stem}-{n}"
    return os.path.join(directory, name)


#: the answers to "where do the new tables go?", asked before tables already in a folder are replaced
NEW_FOLDER, REPLACE = "folder", "replace"


def where_choices(lab: str, tables: str, backup_dir: str) -> Dict[str, str]:
    """The question asked before a conversion, an unpack or an import replaces the tables in ``tables``:
    label → :data:`NEW_FOLDER` (the default: a :func:`dated_folder` in the lab folder ``lab``) or
    :data:`REPLACE` (the old tables kept in ``backup_dir``)."""
    name = os.path.basename(dated_folder(lab))
    here = os.path.realpath(lab) == os.path.realpath(tables)
    into = "here" if here else f"in {os.path.basename(lab.rstrip(os.sep))}/"
    there = "here" if here else f"in {os.path.basename(tables.rstrip(os.sep))}/"
    return {f"Into a new folder {into}, {name}/ (nothing is overwritten)": NEW_FOLDER,
            f"Replace the tables {there} (the old ones are kept in {backup_dir}/)": REPLACE}


def lab_folder(dir_path: str) -> str:
    """The folder holding the lab files the tables in ``dir_path`` came from.

    ``dir_path`` itself, unless its tables were written into a folder of their
    own inside the lab folder -- a ``MagIC_<date>/`` folder Convert made beside
    tables already there (:func:`dated_folder`), or the .tdt import's ``magic3/``
    -- when it is that lab folder, the folder holding ``dir_path``. The log says
    so (``lab_folder`` of its latest entry that records one is ``".."``); a log
    from a build that did not record it counts for a folder named
    ``MagIC_<date>`` whose parent holds a file its log names.
    """
    dir_path = os.path.abspath(os.path.expanduser(dir_path)).rstrip(os.sep) or os.sep
    parent = os.path.dirname(dir_path)
    entries = read_conversions(dir_path)
    recorded = [e["lab_folder"] for e in entries if isinstance(e.get("lab_folder"), str)]
    if recorded:
        return parent if recorded[-1] == os.pardir else dir_path
    if entries and DATED_FOLDER.fullmatch(os.path.basename(dir_path)):
        named = {n for e in entries for n in e.get("files", []) if isinstance(n, str)}
        if any(os.path.isfile(os.path.join(parent, n)) and not os.path.isfile(os.path.join(dir_path, n))
               for n in named):
            return parent
    return dir_path


def read_conversions(dir_path: str) -> List[dict]:
    """The directory's conversion log, oldest first; empty when there is none or it cannot be read."""
    path = os.path.join(dir_path, CONVERSION_LOG)
    if not os.path.isfile(path):
        return []
    try:
        with open(path, encoding="utf-8") as fh:
            entries = json.load(fh)
    except (OSError, ValueError):
        return []
    return [e for e in entries if isinstance(e, dict)] if isinstance(entries, list) else []


def log_name(path: str, dir_path: str) -> str:
    """How the log names a file: relative to the directory, or by its own name when it is kept elsewhere."""
    path, dir_path = os.path.realpath(path), os.path.realpath(dir_path)
    if path.startswith(dir_path + os.sep):
        return os.path.relpath(path, dir_path)
    return os.path.basename(path.rstrip(os.sep))


def file_stamp(path: str) -> dict:
    """``{"size", "mtime", "sha1"}`` of a file, or {} when it is not a readable file."""
    import hashlib
    try:
        st = os.stat(path)
        digest = hashlib.sha1()
        with open(path, "rb") as fh:
            for block in iter(lambda: fh.read(1 << 20), b""):
                digest.update(block)
    except OSError:
        return {}
    return {"size": st.st_size, "mtime": datetime.fromtimestamp(st.st_mtime).isoformat(), "sha1": digest.hexdigest()}


def already_converted(dir_path: str, paths: Sequence[str]) -> List[str]:
    """The files among ``paths`` that the tables in ``dir_path`` already hold, by its :data:`CONVERSION_LOG`.

    A file counts when a conversion that still accounts for the tables
    (:func:`conversion_sources`) lists it under the same name (relative to the
    directory) -- and, when the log stamped it, only while it is the same file:
    the same checksum, or for a stamp without one the same size and
    modification time. A file that has changed since is a new one to convert.
    Returns the names as the log writes them, in the order of ``paths``.
    """
    entries = conversion_sources(read_conversions(dir_path))
    hits = []
    for path in paths:
        path = path if os.path.isabs(path) else os.path.join(dir_path, path)
        name = log_name(path, dir_path)
        for entry in entries:
            if name not in entry.get("files", []):
                continue
            stamp = (entry.get("stamps") or {}).get(name)
            if stamp:
                now = file_stamp(path)
                if stamp.get("sha1"):
                    same = now.get("sha1") == stamp["sha1"]
                else:
                    same = (now.get("size"), now.get("mtime")) == (stamp.get("size"), stamp.get("mtime"))
                if not same:
                    continue
            hits.append(name)
            break
    return hits


def conversion_sources(entries: Sequence[dict]) -> List[dict]:
    """The entries that account for the tables as they stand: the last one that replaced them and every append since."""
    kept: List[dict] = []
    for entry in entries:
        if not entry.get("append"):
            kept = []
        kept.append(entry)
    return kept


def describe_tables(tables: Dict[str, int]) -> str:
    """'309 measurements' when there are any; otherwise the level tables written ('18 samples · 5 sites')."""
    if "measurements" in tables:
        return f"{tables['measurements']:,} measurements"
    return " · ".join(f"{n:,} {t}" for t, n in tables.items()) or "no tables"


def combine_tables(per_table: Dict[str, List[str]], dir_path: str, replaces: Sequence[str] = (),
                   warnings: Optional[list] = None) -> Dict[str, int]:
    """Concatenate each table's files into ``dir_path/<table>.txt``; returns rows per table written.

    Exact duplicate rows are dropped and a row that only names something yields to a
    fuller row naming it. In the tables named by ``replaces`` (see
    :attr:`Format.replaces`) the last file naming a sample or site replaces the rows
    earlier files wrote for it. What the writer had to change (a tab or a line break
    inside a value) is added to ``warnings``.
    """
    from pmagpy.magic_project import magic_write
    written = {}
    for table, paths in per_table.items():
        if not paths:
            continue
        frames = [pd.read_csv(p, sep="\t", header=1, dtype=str, keep_default_na=False) for p in paths]
        df = pd.concat(frames, ignore_index=True, sort=False).replace("", pd.NA)
        if table in replaces:
            df["_file"] = [i for i, frame in enumerate(frames) for _ in range(len(frame))]
            df = _replace_by_name(df, table)
        df = df.drop_duplicates()
        df = _drop_redundant(df, table)
        if table == "locations":
            df = _merge_locations(df)
        if table == "measurements" and "sequence" in df:
            df["sequence"] = range(1, len(df) + 1)
        with contextlib.redirect_stdout(io.StringIO()):
            magic_write(os.path.join(dir_path, f"{table}.txt"), df, table, warnings)
        written[table] = len(df)
    return written


def _merge_locations(df: pd.DataFrame) -> pd.DataFrame:
    """One row per location: files that each named it with their own site coordinates give its bounding box.

    ``lat_n``/``lon_e`` take the largest value and ``lat_s``/``lon_w`` the smallest (a
    location straddling the dateline is not resolved); every other column keeps the
    first value given.
    """
    if "location" not in df or not df["location"].duplicated().any():
        return df
    bounds = {"lat_n": "idxmax", "lat_s": "idxmin", "lon_e": "idxmax", "lon_w": "idxmin"}
    merged = []
    for _, group in df.groupby("location", sort=False):
        row = group.bfill().iloc[0].copy()
        for col, which in bounds.items():
            if col in group:
                values = pd.to_numeric(group[col], errors="coerce").dropna()
                if len(values):
                    row[col] = group[col][getattr(values, which)()]     # as the file wrote it
        merged.append(row)
    return pd.DataFrame(merged).reset_index(drop=True)


# What a field notebook says about a sample's orientation (and its height in the
# section) is taken whole: a blank here in the notebook's row is not filled from
# the placeholder an earlier file wrote (CIT: azimuth 90, dip -90, height 0).
ORIENTATION_COLUMNS = ("azimuth", "azimuth_dec_correction", "dip", "bed_dip", "bed_dip_direction",
                       "orientation_quality", "method_codes", "height")


def _replace_by_name(df: pd.DataFrame, table: str) -> pd.DataFrame:
    """The last file naming a sample/site replaces the rows earlier files wrote for it.

    ``df`` is the concatenation of the files in order — what was already in the
    directory first, then the files just converted — with the file's position in
    ``_file``. A name's rows from its last file are kept, all of them (a field
    notebook writes one row per orientation method), and a column those rows leave
    entirely blank takes the earlier files' value, except for the orientation
    columns. Names only earlier files know keep their rows. Row order is preserved.
    """
    key = table[:-1]
    if key not in df or df["_file"].nunique() < 2:
        return df.drop(columns="_file")
    kept = []
    for name, group in df.groupby(key, sort=False, dropna=False):
        if pd.isna(name):
            kept.append(group)
            continue
        latest = group[group["_file"] == group["_file"].max()].copy()
        earlier = group[group["_file"] != group["_file"].max()]
        if len(earlier):
            known = earlier.ffill().iloc[-1]
            for col in df.columns:
                if col in ORIENTATION_COLUMNS or col == "_file":
                    continue
                if latest[col].isna().all() and pd.notna(known[col]):
                    latest[col] = known[col]
        kept.append(latest)
    return pd.concat(kept).sort_index().drop(columns="_file").reset_index(drop=True)


def _drop_redundant(df: pd.DataFrame, table: str) -> pd.DataFrame:
    """Drop a row that names a specimen/sample/site/location and says nothing else, when a fuller row names it too."""
    key = table[:-1]
    if table == "measurements" or key not in df:
        return df
    ignore = [c for c in ("specimen", "sample", "site", "location", "software_packages", "citations") if c in df]
    rest = df.drop(columns=ignore)
    says_something = rest.notna().any(axis=1) if len(rest.columns) else pd.Series(True, index=df.index)
    named_elsewhere = df[key].duplicated(keep=False)
    return df[says_something | ~named_elsewhere].reset_index(drop=True)


# ----- guessing a format from a directory ----------------------------------------------------


def _looks_like_orient(head: str) -> bool:
    """A field notebook: 'tab <location>' then a header line naming sample_name and mag_azimuth."""
    lines = head.splitlines()
    if len(lines) < 2:
        return False
    header = lines[1].lower().split("\t")
    return "sample_name" in header and "mag_azimuth" in header


_VFTB_EXTENSIONS = (".rmp", ".irm", ".coe", ".hys", ".curie", ".vftb")


def _recognise_content(name: str, head: str, file_name: str = "") -> str:
    """A format key from the beginning of a file whose extension other formats share; '' if none.

    Ikayaki CSV exports and GTK DAT files start with "SQUID"; VFTB exports with "name: ... weight:";
    NGU, East Anglia and Munich files are told apart by the geographic directions they store
    (:func:`pmagpy.convert_2_magic.legacy_lab_format`).
    """
    first = head.split("\n", 1)[0]
    if name.endswith(".csv"):
        return "ikayaki" if first.startswith("SQUID;") and "\n#;" in head else ""
    if name.endswith(_VFTB_EXTENSIONS):
        return "vftb" if first.lower().startswith("name:") and "weight:" in first.lower() else ""
    if name.endswith(".dat"):
        if first.startswith("SQUID") and "Bstr" in head and "Xkomp" in head:
            return "ikayaki"
        return convert.legacy_lab_format(head, file_name)
    return ""


def guess_format(names: Sequence[str], directory: str = "") -> Tuple[str, Dict[str, str]]:
    """A format key from file names (and a peek inside ambiguous ones), and a role per file.

    Offered to the analyst, never assumed. Returns ``("", {})`` when nothing is recognised.
    """
    roles: Dict[str, str] = {}
    lower = {n: n.lower() for n in names}
    sams = [n for n in names if lower[n].endswith(".sam")]
    if sams:
        stems = [os.path.splitext(n)[0].rstrip("-") for n in sams]
        for n in names:
            if n in sams:
                roles[n] = "CIT index"
            elif any(n.startswith(s) for s in stems):
                roles[n] = "CIT specimen"
        return "cit", roles
    orient_files, rennes_files = [], []
    recognised: Dict[str, List[str]] = {}    # format key -> files whose content says so
    for n in names:                      # a downloaded contribution is a .txt like any other: look inside
        if lower[n].endswith((".txt", ".tsv", ".dat", ".csv") + _VFTB_EXTENSIONS) and directory:
            try:
                with open(os.path.join(directory, n), encoding="utf-8-sig", errors="replace") as fh:
                    head = fh.read(4096)
                    more = bool(fh.read(1))
            except OSError:
                continue
            if "Parameters sample & data" in head:
                roles[n] = "Rennes file"
                rennes_files.append(n)
                continue
            if head.startswith("tab") and ">>>>>>>>>>" in head:
                roles[n] = "MagIC contribution file"
                return "magic", roles
            if head.startswith("tab") and _looks_like_orient(head):
                roles[n] = "Orientation file"
                orient_files.append(n)
                continue
            key = _recognise_content(lower[n], head[:head.rfind("\n")] if more else head, n)
            if key:
                roles[n] = FORMATS[key].label
                recognised.setdefault(key, []).append(n)
    if rennes_files:
        return "rennes", {n: roles[n] for n in rennes_files}
    if orient_files:
        return "orient", roles
    if recognised:                       # the format most of the files are in
        key = max(recognised, key=lambda k: len(recognised[k]))
        return key, {n: roles[n] for n in recognised[key]}
    for key in ("col", "rs3", "jr6_jr6", "pmd", "tdt", "livdb", "agm", "utrecht", "2g_asc", "2g_bin"):
        fmt = FORMATS[key]
        hits = [n for n in names if fmt.accepts(n) and fmt.extensions]
        if hits:
            for n in hits:
                roles[n] = fmt.label
            return key, roles
    return "", roles


# ----- the formats -----------------------------------------------------------------------------

FORMATS: Dict[str, Format] = {}


def _add(fmt: Format) -> Format:
    FORMATS[fmt.key] = fmt
    return fmt

EXAMPLES = "data_files/convert_2_magic"      # example paths below are relative to the PmagPy checkout

PROTOCOLS = (("AF", "AF demagnetization"), ("T", "thermal (including Thellier)"), ("N", "NRM only"),
             ("TRM", "TRM acquisition"), ("ANI", "anisotropy"), ("S", "Shaw"), ("I", "IRM acquisition"),
             ("D", "double AF (DC bias)"), ("G", "triple AF (GRM)"), ("CR", "cooling rate"))
CODELIST = Field("codelist", "codes", "Lab protocols", "Every protocol in the file; the steps are decoded by these.",
                 choices=PROTOCOLS)
EXPERIMENT = Field("experiment", "choice", "Experiment", "What the treatment steps in the file are.",
                   required=True,                  # no default on purpose: the file cannot say, so the analyst must
                   choices=(("Demag", "AF and/or thermal demagnetization"), ("PI", "thermal paleointensity (ZI/IZ/IZZI)"),
                            ("ATRM 6", "anisotropy of TRM, 6 positions"), ("AARM 6", "anisotropy of ARM, 6 positions"),
                            ("CR", "cooling rate")))
OR_CON = Field("or_con", "choice", "Orientation convention", "How the file's azimuth and dip give the lab arrow.",
               default="3", choices=(("1", "azimuth; dip = −hade"), ("2", "strike; dip = −hade"),
                                     ("3", "azimuth; dip = 90 − hade"), ("4", "azimuth and dip as given"),
                                     ("5", "azimuth; dip = dip − 90"), ("6", "azimuth − 90; dip = 90 − hade")))
# MagIC's controlled vocabulary for how samples were taken (FS-) and oriented (SO-), as the
# forms offer them to choose from rather than to type (method_codes.json has the full list)
ORIENTATION_CODES = (
    ("SO-MAG", "SO-MAG · magnetic compass"), ("SO-SUN", "SO-SUN · sun compass"),
    ("SO-SM", "SO-SM · magnetic and/or sun compass"), ("SO-SIGHT", "SO-SIGHT · sighting"),
    ("SO-SIGHT-AZ", "SO-SIGHT-AZ · sighting: azimuth"), ("SO-SIGHT-BACK", "SO-SIGHT-BACK · backsighting"),
    ("SO-SIGHT-GF", "SO-SIGHT-GF · sighting: geographic feature"), ("SO-SIGHT-LM", "SO-SIGHT-LM · sighting: landmark"),
    ("SO-GPS-DIFF", "SO-GPS-DIFF · differential GPS"), ("SO-POM", "SO-POM · Pomeroy orientation device"),
    ("SO-CO", "SO-CO · cap-oriented (plaster or similar)"), ("SO-INCL", "SO-INCL · inclinometer"),
    ("SO-V", "SO-V · vertical orientation only (e.g. drill core)"),
    ("SO-CMD-NORTH", "SO-CMD-NORTH · declination corrected to true north"),
    ("SO-CMD-ZERO", "SO-CMD-ZERO · declination correction of zero"),
    ("SO-GT5", "SO-GT5 · orientation uncertainty over 5°"), ("SO-REC", "SO-REC · from corrected and uncorrected data"),
    ("SO-ASO", "SO-ASO · acoustic scanning in drill holes"), ("SO-DML", "SO-DML · deep matter logging in drill holes"),
    ("SO-TENSOR", "SO-TENSOR · tensor tool"), ("SO-NO", "SO-NO · unknown orientation method"),
)
SAMPLING_CODES = (
    ("FS-FD", "FS-FD · field drilling (hand-held drill)"), ("FS-H", "FS-H · hand sample"),
    ("FS-C", "FS-C · coring"), ("FS-C-DRILL", "FS-C-DRILL · coring: drilling"),
    ("FS-C-PISTON", "FS-C-PISTON · coring: piston"), ("FS-C-GRAV", "FS-C-GRAV · coring: gravity"),
    ("FS-C-BOX", "FS-C-BOX · coring: box"), ("FS-C-PUSH", "FS-C-PUSH · coring: push"),
    ("FS-C-ROT", "FS-C-ROT · coring: rotary"), ("FS-C-VIBRA", "FS-C-VIBRA · coring: vibra"),
    ("FS-D", "FS-D · dredging"), ("FS-AT", "FS-AT · adhesive tape"), ("FS-SS-C", "FS-SS-C · cubed subsample of core"),
    ("FS-LOC-GPS", "FS-LOC-GPS · location by GPS"), ("FS-LOC-MAP", "FS-LOC-MAP · location from a map"),
    ("FS-LOC-GOOGLE", "FS-LOC-GOOGLE · location from Google Maps/Earth"),
    ("FS-LOC-GIS", "FS-LOC-GIS · location from GIS"), ("FS-LOC-UTM", "FS-LOC-UTM · location from UTM"),
) + ORIENTATION_CODES
GMETHS = Field("gmeths", "codes", "Sampling method codes", "How the samples were taken (FS-) and oriented (SO-).",
               default="FS-FD:SO-POM", choices=SAMPLING_CODES)
SAVELAST = Field("savelast", "bool", "Keep only the last replicate", "Instead of averaging repeated steps.", default=False)


def _generic_naming(values: dict) -> dict:
    """``generic``'s ``sample_nc``/``site_nc`` lists from the two-part choices in the form."""
    out = {}
    for key in ("sample", "site"):
        how, n = values.get(f"{key}_nc_how", "same"), values.get(f"{key}_nc_n", 0)
        if how == "same":
            continue
        code = {"initial": 0, "terminal": 1, "delimiter": 2}[how]
        out[f"{key}_nc"] = [code, n if code == 2 else int(n or 0)]
    return out


NC_HOW = (("same", "same as the level below"), ("initial", "the first N characters"),
          ("terminal", "all but the last N characters"), ("delimiter", "the part before a delimiter"))
SAMPLE_NC_HOW = Field("sample_nc_how", "choice", "Sample name is", "How the sample name comes from the specimen name.",
                      default="same", choices=NC_HOW)
SAMPLE_NC_N = Field("sample_nc_n", "text", "… N or delimiter", "Characters to keep or strip, or the delimiter.", default="0")
SITE_NC_HOW = Field("site_nc_how", "choice", "Site name is", "How the site name comes from the sample name.",
                    default="same", choices=NC_HOW)
SITE_NC_N = Field("site_nc_n", "text", "… N or delimiter", "Characters to keep or strip, or the delimiter.", default="0")


_add(Format(
    "sio", "SIO", convert.sio,
    fields=(*DEMAG_BLOCK, CODELIST, LABFIELD, PHI, THETA, PEAKFIELD,
            Field("coil", "choice", "IRM coil", "ASC coil used when IRM fields are in volts.",
                  choices=(("", "fields in T"), ("1", "coil 1"), ("2", "coil 2"), ("3", "coil 3"))),
            Field("cooling_rates", "text", "Cooling rates", "For CR experiments: comma-separated K/min, matching XXX.10, .20 …"),
            INSTRUMENT, TIMEZONE),
    extensions=(".dat", ".txt", ".mag"),
    examples=(("sio_magic/sio_af_example.dat", {"codelist": ["AF"], "location": "Hawaii", "specnum": 1}),
              ("sio_magic/sio_thermal_example.dat", {"codelist": ["T"], "specnum": 1, "labfield": 25})),
    notes="Scripps format: one line per measurement, tab or space delimited."))

_add(Format(
    "cit", "CIT", convert.cit,
    fields=(Field("location", "text", "Location name", "The MagIC location these sites belong to.", default="unknown"),
            Field("sitename", "text", "Site name", "One site for every specimen in the file; blank to read it from the names."),
            Field("samp_con", "naming", "Sample naming convention", "How the site name is read from the sample name.",
                  default="3"),
            SPECNUM,
            # CIT steps are already averaged over the measurement orientations, so a repeated step
            # is a remeasurement worth keeping; Pmag GUI's CIT dialog also keeps them
            Field("noave", "bool", "Replicate measurements", NOAVE.help, default=True, choices=REPLICATES),
            USER,
            Field("methods", "codes", "Orientation method codes",
                  "How the samples were oriented. SO-CMD-NORTH (the .sam header's declination correction) is "
                  "always added; a specimen file whose first line says \"sun compass\" gets SO-SUN in place "
                  "of SO-MAG.", default="",
                  choices=ORIENTATION_CODES),
            Field("meas_n_orient", "int", "Orientations per measurement", "Number of positions the specimen was measured in.",
                  default=8),
            Field("norm", "choice", "Normalization", "Units of the volume or mass in the specimen files "
                  "(exactly 1.0 means not normalized).", default="cc",
                  choices=(("cc", "cm³"), ("m3", "m³"), ("g", "g"), ("kg", "kg")))),
    kwargs={"mag_file": "magfile", "location": "locname"},
    extensions=(".sam",),
    examples=(("cit_magic/PI47/PI47-.sam", {"location": "Slate Islands", "samp_con": "2", "specnum": 1}),
              ("cit_magic/MIT/7325B/7325B.sam", {"samp_con": "1"}),
              ("cit_magic/USGS/bl9-1/bl9-1.sam", {"samp_con": "1"})),
    notes="Choose the .sam index file; the specimen files it lists must sit beside it. Site latitude and "
          "longitude come from the .sam header (to its precision)."))

_add(Format(
    "2g_bin", "2G binary", convert._2g_bin,
    fields=(LOCATION, Field("samp_con", "naming", "Sample naming convention", "", default="2"), SPECNUM, LAT, LON, NOAVE, USER,
            OR_CON, GMETHS, EXPERIMENT, LABFIELD, PHI, THETA, INSTRUMENT, SAVELAST,
            Field("dec_corr", "bool", "Declination corrected", "The file's azimuths are already true north.", default=True),
            Field("specname", "bool", "Specimen name from file name", "Rather than from inside the file.", default=False)),
    kwargs={"phi": "labfield_phi", "theta": "labfield_theta", "instrument": "inst"},
    input_dir_kw="input_dir",
    extensions=(".dat",),
    examples=(("2g_bin_magic/mn1/mn001-1a.dat", {}),),
    notes="One binary file per specimen; choose them all."))

_add(Format(
    "2g_asc", "2G ASCII", convert._2g_asc,
    fields=(LOCATION, Field("samp_con", "naming", "Sample naming convention", "", default="2"), SPECNUM, LAT, LON, NOAVE, USER,
            OR_CON, GMETHS, EXPERIMENT, INSTRUMENT, SAVELAST),
    kwargs={"instrument": "inst"},
    input_dir_kw="input_dir",
    extensions=(".asc",),
    examples=(("2g_asc_magic/_2g_asc/DR3B.asc", {}), ("2g_asc_magic/_2g_asc/OK3_15af.asc", {}))))

_add(Format(
    "generic", "Generic (PmagPy)", convert.generic,
    fields=(EXPERIMENT, LOCATION, SAMPLE_NC_HOW, SAMPLE_NC_N, SITE_NC_HOW, SITE_NC_N, LAT, LON, NOAVE, USER,
            LABFIELD, PHI, THETA,
            Field("cooling_times_list", "text", "Cooling times", "For CR experiments: comma-separated K/min.")),
    kwargs={"mag_file": "magfile", "phi": "labfield_phi", "theta": "labfield_theta"},
    prepare=_generic_naming,
    extensions=(".txt", ".dat", ".csv"),
    examples=(("generic_magic/generic_magic_example.txt", {"experiment": "Demag"}),),
    notes="PmagPy's own tab-delimited layout — see the generic_magic help for the columns."))

_add(Format(
    "huji", "HUJI", convert.huji,
    fields=(LOCATION, SAMP_CON, SPECNUM, NOAVE, USER, Field("codelist", "codes", "Lab protocols", "Every protocol in the file.", required=True,
                                choices=tuple(c for c in PROTOCOLS if c[0] in ("AF", "T", "N", "TRM", "ANI", "CR"))),
            LABFIELD, PHI, THETA,
            Field("datafile", "text", "Orientation file", "Optional: the .dat file of sample orientations, in the "
                  "same folder as the data file."),
            Field("CR_cooling_times", "text", "Cooling times", "For cooling-rate (CR) files: comma-separated K/min, "
                  "in the order of the steps' cooling-rate codes.")),
    kwargs={"mag_file": "magfile"},
    extensions=(".txt", ".dat"),
    examples=(("huji_magic/Massada_AF_HUJI_new_format.txt", {"codelist": ["AF"]}),),
    notes="Hebrew University format; the demagnetization data file goes with an optional .dat of sample orientations."))

_add(Format(
    "ldeo", "LDEO", convert.ldeo,
    fields=(LOCATION, SAMP_CON, SPECNUM, NOAVE,
            Field("codelist", "codes", "Lab protocols", CODELIST.help + " Required: the file does not say.",
                  required=True, choices=PROTOCOLS), LABFIELD, PHI, THETA, PEAKFIELD,
            Field("coil", "choice", "IRM coil", "ASC coil used when IRM fields are in volts.",
                  choices=(("", "fields in T"), ("1", "coil 1"), ("2", "coil 2"), ("3", "coil 3"))),
            Field("mass_or_vol", "choice", "Normalized by", "What the file's normalization column holds.", default="v",
                  choices=(("v", "volume"), ("m", "mass")))),
    kwargs={"mag_file": "magfile"},
    extensions=(".dat", ".txt"),
    examples=(("ldeo_magic/ldeo_magic_example.dat", {"codelist": ["AF"]}),)))

_add(Format(
    "pmd", "PMD (Enkin)", convert.pmd,
    fields=(LOCATION, SAMP_CON, SPECNUM, LAT, LON, NOAVE, METH_CODE,
            Field("dmg", "choice", "Demagnetization", "When the file does not say (PAL files are thermal).",
                  choices=(("", "read from the file"), ("af", "AF"), ("t", "thermal")))),
    extensions=(".pmd",),
    examples=(("pmd_magic/UCSC/PMD/ss0207a.pmd", {}), ("pmd_magic/IPGP/0110C.PMD", {}), ("pmd_magic/IPGP/0210C.pmd", {})),
    notes="One .pmd file per specimen; choose them all."))

_add(Format(
    "jr6_jr6", "JR6 (.jr6)", convert.jr6_jr6,
    fields=(LOCATION, SAMP_CON, JR6_SPECNUM, LAT, LON, NOAVE,
            USER, VOLUME, METH_CODE,
            Field("JR", "bool", "JR5 format", "The file came from an AGICO JR5, not a JR6.", default=False)),
    extensions=(".jr6",),
    examples=(("jr6_magic/AF.jr6", {}), ("jr6_magic/TRM.jr6", {}), ("jr6_magic/SML07.JR6", {})),
    notes="AGICO .jr6 binary-style export; one file can hold many specimens."))

_add(Format(
    "rs3", "Remasoft (.rs3)", convert.rs3,
    fields=(LOCATION, SAMP_CON, SPECNUM, LAT, LON,
            # every row is kept: the limits of the stored fits count the file's rows
            Field("noave", "bool", "Replicate measurements", "Kept as separate rows: the limits of the fits "
                  "saved in Remasoft refer to them.", default=True, choices=REPLICATES),
            USER, INSTRUMENT,
            Field("meth_code", "codes", "Orientation method codes", "How the samples were oriented "
                  "(written as SO-NO when none is given).", choices=ORIENTATION_CODES),
            Field("interpretations", "bool", "Bring in the saved fits",
                  "The lines and great circles saved in Remasoft become the specimens table.", default=True),
            Field("m_rows", "choice", "Steps with ID M", "When the step column's heading gives no unit (Step[ ]).",
                  default="", choices=(("", "stop: the file does not say"), ("T", "thermal, °C"),
                                       ("A", "alternating field, mT"))),
            Field("specname", "bool", "Specimen name from file name",
                  "Remasoft keeps only the first 8 characters of a name read from a 2G file.", default=False),
            Field("tolerance", "float", "Orientation check (°)", "Largest angle allowed between the geographic "
                  "directions in the file and those calculated from the converted orientation.", default=0.5)),
    together=True,
    extensions=(".rs3",),
    examples=(("rs3_magic/PRG2-1C.rs3", {}), ("rs3_magic/BO6-6-3.rs3", {})),
    notes="AGICO Remasoft files, one specimen each; choose them all. They are converted together, so a specimen "
          "saved twice is found. The orientation parameters P1–P4 are converted to MagIC's azimuth and dip."))

_add(Format(
    "rennes", "Rennes (Geosciences Rennes)", convert.rennes,
    fields=(LOCATION, LAT, LON, USER, INSTRUMENT,
            Field("meth_code", "codes", "Orientation method codes", "How the samples were oriented (written as "
                  "SO-NO when none is given); the file's magnetic and sun compass azimuths go to each sample's "
                  "description.", choices=ORIENTATION_CODES),
            Field("tolerance", "float", "Orientation check (°)", "Largest angle allowed between the in situ "
                  "directions in the file and those calculated from the converted orientation.", default=0.5)),
    together=True,
    extensions=(".txt", ".dat"),
    examples=(("rennes_magic/rennesFormat.txt", {}),),
    notes="Text files of the Geosciences Rennes laboratory: specimen blocks with the site, sample and specimen "
          "names, the AGICO orientation code and each step in specimen, in situ and tilt-corrected coordinates. "
          "The orientation is checked against the file's own in situ directions."))

DEMAG = Field("demag", "choice", "Demagnetization", "The file does not say.", required=True,
              choices=(("AF", "alternating field, steps in mT"), ("T", "thermal, steps in °C")))
LEGACY_VOLUME = Field("volume", "float", "Specimen volume (cm³)", "Used only when the file gives none.")
LEGACY_UNITS = (" Intensities are read as mA/m and bedding as dip direction, as Paleomagnetism.org reads them; "
                "neither is documented.")

_add(Format(
    "ngu", "NGU (Norway)", convert.ngu,
    fields=(LOCATION, SAMP_CON, SPECNUM, LAT, LON, DEMAG, NOAVE, USER, INSTRUMENT, LEGACY_VOLUME),
    extensions=(".dat",),
    examples=(("ngu_magic/ngu.dat", {"demag": "T"}),),
    notes="Geological Survey of Norway, one specimen per file; the stored geographic directions check the "
          "orientation." + LEGACY_UNITS))

_add(Format(
    "anglia", "East Anglia", convert.anglia,
    fields=(LOCATION, SAMP_CON, SPECNUM, LAT, LON, DEMAG, NOAVE, USER, INSTRUMENT, LEGACY_VOLUME),
    extensions=(".dat",),
    examples=(("anglia_magic/ANGLIA.dat", {"demag": "AF"}),),
    notes="University of East Anglia, one specimen per file; the stored geographic directions check the "
          "orientation." + LEGACY_UNITS))

_add(Format(
    "munich", "Munich (older LMU)", convert.munich,
    fields=(LOCATION, SAMP_CON, SPECNUM, LAT, LON, DEMAG, NOAVE, USER, INSTRUMENT,
            Field("volume", "float", "Specimen volume (cm³)", "The file gives none; with it, moments are written too.")),
    extensions=(".dat",),
    examples=(("munich_magic/munich.dat", {"demag": "AF"}),),
    notes="Older LMU Munich format (LMU now writes PaleoMac .pmd); the stored geographic and tilt-corrected "
          "directions check the orientation." + LEGACY_UNITS))

_add(Format(
    "ikayaki", "Ikayaki / GTK (Helsinki)", convert.ikayaki,
    fields=(LOCATION, SAMP_CON, SPECNUM, LAT, LON, NOAVE, USER, INSTRUMENT,
            Field("meth_code", "codes", "Orientation method codes", "How the samples were oriented "
                  "(written as SO-NO when none is given).", choices=ORIENTATION_CODES),
            Field("tolerance", "float", "Orientation check (°)", "Largest angle allowed between the geographic "
                  "directions in the file and those calculated from the converted orientation.", default=0.5)),
    together=True,
    extensions=(".csv", ".dat"),
    examples=(("ikayaki_magic/helsinki.csv", {}), ("ikayaki_magic/helsinki-block.csv", {}),
              ("ikayaki_magic/GTK.dat", {})),
    notes="Helsinki (Ikayaki) CSV exports and GTK DAT files, one specimen each; choose them all. Core and hand "
          "samples are oriented as Ikayaki orients them, checked against the geographic directions in each file."))

_add(Format(
    "jr6_txt", "JR6 (.txt)", convert.jr6_txt,
    fields=(LOCATION, SAMP_CON, JR6_SPECNUM, LAT, LON, NOAVE,
            USER, VOLUME, METH_CODE, TIMEZONE),
    extensions=(".txt",),
    examples=(("jr6_magic/AP12.txt", {}),),
    notes="AGICO Rema6 text export."))

_add(Format(
    "utrecht", "Utrecht", convert.utrecht,
    fields=(LOCATION, Field("samp_con", "naming", "Sample naming convention", "", default="2"),
            Field("specnum", "int", "Specimen characters", SPECNUM.help, default=1), LAT, LON, NOAVE,
            METH_CODE, LABFIELD, PHI, THETA,
            Field("meas_n_orient", "int", "Orientations per measurement", "", default=8),
            Field("dmy_flag", "bool", "Dates are day-month-year", "Rather than month-day-year.", default=False)),
    extensions=(".af", ".th", ".dat"),
    examples=(("utrecht_magic/Utrecht_Example.af", {}),)))

_add(Format(
    "bgc", "BGC", convert.bgc,
    fields=(LOCATION, Field("site", "text", "Site name", "One site for the whole file; blank to read it from the names."),
            SAMP_CON, SPECNUM, NOAVE, USER, VOLUME, METH_CODE,
            Field("timezone", "text", "Time zone", TIMEZONE.help, default="US/Pacific")),
    examples=(("bgc_magic/96MT.05.01", {}),),
    notes="Berkeley Geochronology Center format; one file per specimen."))

_add(Format(
    "mini", "MINI", convert.mini,
    fields=(NOAVE, USER, VOLUME, INSTRUMENT, Field("meth_code", "choice", "Experiment", METH_CODE.help,
                                                    default="LP-NO", choices=METH_CODE.choices)),
    kwargs={"mag_file": "magfile", "instrument": "inst", "meth_code": "methcode"},
    outputs={"measurements": "meas_file"},
    examples=(("mini_magic/Peru_rev1.txt", {}),),
    notes="Writes measurements only — specimens, samples and sites are made afterwards."))

_add(Format(
    "tdt", "TDT (ThellierTool)", convert.tdt,
    fields=(Field("experiment", "choice", "Experiment", "", default="Thellier",
                  choices=(("Thellier", "Thellier-type paleointensity"), ("ATRM 6 pos", "anisotropy of TRM, 6 positions"),
                           ("NLT", "non-linear TRM"))),
            LOCATION, USER,
            Field("lab_dec", "float", "Lab field declination", "In specimen coordinates.", default=0),
            Field("lab_inc", "float", "Lab field inclination", "In specimen coordinates.", default=90),
            Field("moment_units", "choice", "Moment units", "As written in the files.", default="mA/m",
                  choices=(("mA/m", "mA/m"), ("emu", "emu"), ("Am^2", "A m²"))),
            Field("spec_name_con", "choice", "Specimen name from", "", default="1",
                  choices=(("1", "the first column"), ("2", "the file name"))),
            Field("samp_name_con", "choice", "Sample name is", "", default="sample=specimen",
                  choices=(("sample=specimen", "the specimen name"), ("no. of initial characters", "the first N characters"),
                           ("no. of terminal characters", "all but the last N characters"),
                           ("character delimited", "the part before a delimiter"))),
            Field("samp_name_chars", "text", "… N or delimiter", "", default="0"),
            Field("site_name_con", "choice", "Site name is", "", default="site=sample",
                  choices=(("site=sample", "the sample name"), ("no. of initial characters", "the first N characters"),
                           ("no. of terminal characters", "all but the last N characters"),
                           ("character delimited", "the part before a delimiter"))),
            Field("site_name_chars", "text", "… N or delimiter", "", default="0"),
            VOLUME),
    kwargs={"experiment": "experiment_name"},
    file_kw="input_dir_path", output_dir_kw="output_dir_path", takes_directory=True,
    outputs={"measurements": "meas_file_name", "specimens": "spec_file_name", "samples": "samp_file_name",
             "sites": "site_file_name", "locations": "loc_file_name"},
    extensions=(".tdt",),
    examples=(("tdt_magic", {}),),
    notes="Converts every .tdt file in the directory at once."))

LIVDB_NAMING = (("sample=specimen", "the specimen name"), ("no. of terminate characters", "all but the last N characters"),
                ("character delimited", "the part before the last delimiter"))
_add(Format(
    "livdb", "Livdb (Liverpool)", convert.livdb,
    fields=(LOCATION,
            Field("samp_name_con", "choice", "Sample name is", "", default="sample=specimen", choices=LIVDB_NAMING),
            Field("samp_num_chars", "text", "… N or delimiter", "For the two conventions that need one.", default="0"),
            Field("site_name_con", "choice", "Site name is", "", default="site=sample",
                  choices=(("site=sample", "the sample name"),) + LIVDB_NAMING[1:]),
            Field("site_num_chars", "text", "… N or delimiter", "For the two conventions that need one.", default="0")),
    kwargs={"location": "location_name"},
    file_kw="input_dir_path", output_dir_kw="output_dir_path", takes_directory=True,
    outputs={"measurements": "meas_out", "specimens": "spec_out", "samples": "samp_out",
             "sites": "site_out", "locations": "loc_out"},
    extensions=(".livdb", ".livdb.csv"),
    examples=(("livdb_magic/TH_IZZI+", {"location": "ATPI"}), ("livdb_magic/MW_IZZI+andC++", {"location": "NVPA"}),
              ("livdb_magic/MW_P", {"location": "Perp"})),
    notes="Liverpool's Livdb exports (.livdb or .csv), thermal and microwave paleointensity protocols; "
          "converts every such file in the directory at once, so keep one location per directory."))

_add(Format(
    "agm", "AGM / VSM (MicroMag)", convert.agm,
    fields=(LOCATION, SAMP_CON, SPECNUM, USER, INSTRUMENT,
            Field("specimen", "text", "Specimen name", "Blank to take it from the file name."),
            Field("fmt", "choice", "File layout", "MicroMag 2900 ASCII files are recognized from their header "
                  "whatever is chosen here.", default="new",
                  choices=(("new", "current MicroMag header"), ("old", "old MicroMag header"), ("xy", "two columns: field, moment"))),
            Field("units", "choice", "Units in the file", "", default="cgs", choices=(("cgs", "cgs"), ("SI", "SI"))),
            Field("bak", "bool", "Backfield (IRM) curve", "The file is a DCD/backfield run, not a hysteresis loop; its remanence column "
                  "is written.", default=False)),
    file_kw="agm_file",
    outputs={"measurements": "meas_outfile", "specimens": "spec_outfile", "samples": "samp_outfile",
             "sites": "site_outfile", "locations": "loc_outfile"},
    extensions=(".agm", ".irm", ".hys", ".dcd"),
    examples=(("agm_magic/agm_magic_example.agm", {"fmt": "old"}),
              ("agm_magic/agm_magic_example.irm", {"fmt": "old", "bak": True, "instrument": "SIO-FLO"})),
    notes="One file per curve; choose the hysteresis loops and backfield curves separately."))

_add(Format(
    "vftb", "VFTB (Petersen)", convert.vftb,
    fields=(LOCATION, Field("samp_con", "naming", "Sample naming convention", "", default="5"), SPECNUM, USER,
            INSTRUMENT, Field("specimen", "text", "Specimen name", "Blank to take it from the file name."),
            Field("experiment_type", "choice", "Curve", "", default="",
                  choices=(("", "from the file extension (.rmp, .irm, .coe, .hys)"),
                           ("thermomagnetic", "thermomagnetic curve (LP-IMT)"), ("irm", "IRM acquisition (LP-IRM)"),
                           ("backfield", "backfield (LP-IRM-DCD)"), ("hysteresis", "hysteresis loop (LP-HYS)"))),
            Field("units", "choice", "Field units", "Used only when the column headings do not say.", default="cgs",
                  choices=(("cgs", "Oe"), ("SI", "tesla")))),
    file_kw="vftb_file",
    outputs={"measurements": "meas_outfile", "specimens": "spec_outfile", "samples": "samp_outfile",
             "sites": "site_outfile", "locations": "loc_outfile"},
    extensions=(".rmp", ".irm", ".coe", ".hys", ".curie", ".vftb"),
    examples=(("vftb_magic/PRG1-2.rmp", {}), ("vftb_magic/PRG1-2.hys", {}), ("vftb_magic/PRG1-2.coe", {})),
    notes="Variable Field Translation Balance exports, one curve per file."))

_add(Format(
    "mst", "Curie balance (M–T)", convert.mst,
    fields=(Field("spec_name", "text", "Specimen name", "", required=True), LOCATION, SAMP_CON, SPECNUM, USER,
            Field("labfield", "float", "Applied field (T)", "The field the magnetization was measured in.",
                  default=0.5)),
    file_kw="infile",
    outputs={"measurements": "meas_file"},
    examples=(("mst_magic/curie_example.dat", {"spec_name": "curie1"}),),
    notes="Two columns: temperature (°C) and magnetization. Writes measurements only."))

_add(Format(
    "s_magic", "Anisotropy tensors (.s)", convert.s_magic,
    fields=(Field("atype", "choice", "Anisotropy type", "", default="AMS",
                  choices=(("AMS", "AMS"), ("AARM", "AARM"), ("ATRM", "ATRM"))),
            Field("coord_type", "choice", "Coordinates", "", default="s",
                  choices=(("s", "specimen"), ("g", "geographic"), ("t", "tilt corrected"))),
            Field("name_in_file", "bool", "Specimen name first on each line", "", default=False),
            Field("spec", "text", "Specimen name", "When the lines do not name their specimens.", default="unknown"),
            Field("sigma", "bool", "Last column is sigma", "", default=False),
            Field("sitename", "text", "Site name", "", default="unknown"),
            SAMP_CON, SPECNUM, LOCATION, USER),
    file_kw="sfile",
    outputs={"specimens": "anisfile"},
    extensions=(".s",),
    examples=(("s_magic/s_magic_example.dat", {}),),
    notes="Six tensor elements per line (X11 X22 X33 X12 X23 X13), as k15_s and the AGICO exports give them."))

_add(Format(
    "iodp_samples", "IODP samples (LIMS)", convert.iodp_samples_csv,
    fields=(Field("comp_depth_key", "text", "Composite depth column", "The LIMS column to use for composite depth.",
                  default="Top depth CSF-B (m)"),
            LAT, LON,
            Field("exp_name", "text", "Expedition", "For the locations table."),
            Field("exp_desc", "text", "Expedition description", ""),
            Field("age_low", "float", "Youngest age (Ma)", "", default=0),
            Field("age_high", "float", "Oldest age (Ma)", "", default=200)),
    file_kw="lims_sample_file",
    outputs={"specimens": "spec_file", "samples": "samp_file", "sites": "site_file", "locations": "loc_file"},
    extensions=(".csv",),
    examples=(("../iodp_magic/U999A/samples_17_5_2019.csv", {"lat": -56.557775, "lon": -42.64212833333333}),),
    notes="The LIMS sample report; run it first — the measurement converters need the specimens it makes."))

_add(Format(
    "iodp_srm", "IODP SRM section (LORE)", convert.iodp_srm_lore,
    fields=(Field("comp_depth_key", "text", "Composite depth column", "", default="Depth CSF-B (m)"), LAT, LON, NOAVE),
    file_kw="srm_file",
    outputs={"measurements": "meas_file", "specimens": "spec_file", "samples": "samp_file", "sites": "site_file"},
    extensions=(".csv",),
    examples=(("../iodp_magic/U999A/SRM_archive_data/srmsection_17_5_2019.csv", {"lat": -56.557775, "lon": -42.64212833333333}),),
    notes="Archive-half section measurements; makes its own specimens, samples and sites for the section pieces."))

_add(Format(
    "iodp_dscr", "IODP SRM discrete (LORE)", convert.iodp_dscr_lore,
    fields=(Field("volume", "float", "Specimen volume (cm³)", VOLUME.help, default=7), NOAVE),
    file_kw="dscr_file",
    outputs={"measurements": "meas_file"},
    needs={"specimens": "spec_file"},
    extensions=(".csv",),
    examples=(("../iodp_magic/U999A/SRM_discrete_data/srmdiscrete_17_5_2019.csv", {}),),
    notes="convert the LIMS sample report with IODP samples first."))

_add(Format(
    "iodp_jr6", "IODP JR6 (LORE)", convert.iodp_jr6_lore,
    fields=(Field("volume", "float", "Specimen volume (cm³)", VOLUME.help, default=7),
            Field("dc_field", "float", "ARM DC field (T)", "", default=5e-05), SPECNUM, NOAVE),
    file_kw="jr6_file",
    outputs={"measurements": "meas_file"},
    needs={"specimens": "spec_file"},
    extensions=(".csv",),
    examples=(("../iodp_magic/U999A/JR6_data/spinner_17_5_2019.csv", {}),),
    notes="convert the LIMS sample report with IODP samples first."))

_add(Format(
    "iodp_kly4s", "IODP KLY4S (LORE)", convert.iodp_kly4s_lore,
    fields=(Field("instrument", "text", "Instrument", INSTRUMENT.help, default="IODP-KLY4S"),
            Field("actual_volume", "float", "Actual volume (cm³)",
                  "The shipboard software assumes a nominal 8 or 10 cm³; give the real volume to rescale.")),
    file_kw="kly4s_file",
    outputs={"measurements": "meas_out", "specimens": "spec_out"},
    needs={"specimens": "spec_infile"},
    extensions=(".csv",),
    examples=(("../iodp_magic/U999A/KLY4S_data/ex-kappa_17_5_2019.csv", {}),),
    notes="The LORE 'ex-kappa' report: bulk susceptibility and the AMS tensor per specimen. Convert the "
          "LIMS sample report with IODP samples first; the results open in Anisotropy."))


# ----- Kappabridge exports: anisotropy of susceptibility, opened by the Anisotropy app ---------------

KLY_INSTRUMENT = Field("instrument", "text", "Instrument", INSTRUMENT.help, default="SIO-KLY4S")
SUFAR_OR_CON = Field("or_con", "choice", "Orientation convention",
                     "Leave 'as written' to apply the file's AGICO orientation parameters (P1–P4); otherwise the "
                     "azimuth and dip are read with this convention and P1–P3 are not used.",
                     default="", choices=(("", "as written in the file"), *OR_CON.choices))
STATIC_15 = Field("static_15_position_mode", "bool", "Static 15-position mode",
                  "The file is from the static (not spinning) 15-position measurement scheme.", default=False)
SPECNAME_FROM_FILE = Field("specname", "bool", "Specimen name from the file name",
                           "Use the file's stem as the specimen name instead of the name inside the file.", default=False)
PRESERVE_CASE = Field("preserve_case", "bool", "Keep the case of names",
                      "Untick to lower-case specimen, sample and site names as the command-line converter does.",
                      default=True)

_add(Format(
    "k15", "Kappabridge 15-position (.k15)", convert.k15,
    fields=(LOCATION, SAMP_CON, SPECNUM),
    kwargs={"samp_con": "sample_naming_con"},
    file_kw="k15file",
    outputs={"measurements": "meas_file", "specimens": "aniso_outfile", "samples": "samp_file"},
    extensions=(".k15", ".dat", ".txt"),
    examples=(("k15_magic/k15_example.dat", {"location": "Trinidad"}),),
    notes="Jelinek's 15-position scheme: a line 'specimen [azimuth plunge strike dip]' then three lines of five "
          "susceptibilities per specimen. Writes the 15 measurements and the tensor (aniso_s) per specimen, in "
          "specimen, geographic and tilt-corrected coordinates when the orientations are given."))

_add(Format(
    "kly4s", "KLY4S (SIO LabView)", convert.kly4s,
    fields=(LOCATION, SAMP_CON, SPECNUM, OR_CON, USER, KLY_INSTRUMENT),
    kwargs={"location": "locname", "instrument": "inst"},
    file_kw="infile",
    outputs={"measurements": "measfile", "specimens": "spec_outfile", "samples": "samp_outfile", "sites": "site_outfile"},
    extensions=(".dat", ".txt"),
    examples=(("kly4s_magic/KLY4S_magic_example.dat", {"location": "IODP Expedition 318"}),),
    notes="One line per specimen as the SIO KLY4S LabView program writes it (normalised tensor, bulk "
          "susceptibility, temperature, field, date, operator). Writes the bulk measurement and the tensor per specimen."))

_add(Format(
    "sufar4", "SUFAR 4 (AGICO .asc)", convert.sufar4,
    fields=(LOCATION, SAMP_CON, SPECNUM, SUFAR_OR_CON, STATIC_15, SPECNAME_FROM_FILE, PRESERVE_CASE, USER, INSTRUMENT),
    kwargs={"location": "locname", "samp_con": "sample_naming_con"},
    file_kw="ascfile",
    outputs={"measurements": "meas_output", "specimens": "spec_outfile", "samples": "samp_outfile", "sites": "site_outfile"},
    extensions=(".asc", ".txt"),
    examples=(("sufar_asc_magic/sufar4-asc_magic_example.txt", {"location": "IODP Expedition 318"}),),
    notes="The ASCII report AGICO's SUFAR program writes for a Kappabridge (one or many specimens per file). Writes "
          "the bulk susceptibility measurement, the tensor per specimen with the file's own orientation, and the "
          "sample orientation the operator entered."))


# ----- field notebooks: the samples and sites, before any measurement ------------------------------

ORIENT_CON = Field("or_con", "choice", "Orientation convention",
                   "How the notebook's mag_azimuth and field_dip give the lab arrow (hade: degrees from vertical).",
                   default="1", choices=(("1", "Pomeroy: azimuth of the drill direction; dip = −hade"),
                                         ("2", "strike of the plane normal to the drill direction; dip = −hade"),
                                         ("3", "azimuth of the drill direction; dip = 90 − hade"),
                                         ("4", "azimuth and dip as written (unoriented samples too)"),
                                         ("5", "AzDip: azimuth; dip = dip − 90"),
                                         ("6", "azimuth − 90; dip = 90 − hade"),
                                         ("8", "azimuth − 180; dip = 90 − hade")))
DEC_CORRECTION_CON = Field("dec_correction_con", "choice", "Magnetic declination",
                           "How the compass azimuths are corrected to true north.", default="1",
                           choices=(("1", "IGRF at each site's latitude, longitude and date"),
                                    ("2", "a correction I supply (below)"),
                                    ("3", "already corrected in the file"),
                                    ("4", "correct mag_azimuth but not bedding_dip_direction")))
DEC_CORRECTION = Field("dec_correction", "float", "Declination correction (°)",
                       "Added to every azimuth when the declination choice is 'a correction I supply'.", default=0)
BED_CORRECTION = Field("bed_correction", "bool", "Correct bedding for declination",
                       "Apply the declination correction to bedding_dip_direction as well.", default=True)
HOURS_FROM_GMT = Field("hours_from_gmt", "float", "Hours from GMT",
                       "Subtracted from the notebook's hh:mm to reach GMT, for sun-compass azimuths.", default=0)
AVERAGE_BEDDING = Field("average_bedding", "bool", "Average the bedding",
                        "Give every sample the Fisher mean of the bedding poles in the file.", default=False)


def _azdip_naming(values: dict) -> dict:
    """``azdip_magic`` takes the naming code and its character count as two arguments."""
    code = naming_code(values.get("samp_con") or "1")
    if "-" in code:
        samp_con, z = code.split("-", 1)
        return {"samp_con": samp_con, "Z": int(z)}
    return {"samp_con": code, "Z": 1}


_add(Format(
    "orient", "Orientation file (field notebook)", Deferred("pmagpy.ipmag", "orientation_magic"),
    fields=(ORIENT_CON, DEC_CORRECTION_CON, DEC_CORRECTION, BED_CORRECTION, SAMP_CON, HOURS_FROM_GMT,
            GMETHS,
            AVERAGE_BEDDING),
    kwargs={"gmeths": "method_codes"},
    file_kw="orient_file", output_dir_kw="output_dir_path",
    outputs={"samples": "samp_file", "sites": "site_file"},
    replaces=("samples", "sites"),
    extensions=(".txt", ".tsv", ".dat"),
    examples=(("../orientation_magic/orient_example.txt", {"gmeths": "FS-FD"}),),
    notes="PmagPy's tab-delimited field notebook: 'tab <location>' on the first line, then sample_name, "
          "mag_azimuth, field_dip, date, lat, long, bedding and the rest; blank cells inherit the row above. "
          "Writes samples and sites (and images); the measurements come from the lab files afterwards."))

_add(Format(
    "azdip", "AzDip file", Deferred("pmagpy.ipmag", "azdip_magic"),
    fields=(LOCATION, SAMP_CON, Field("gmeths", "codes", "Sampling method codes", GMETHS.help, default="FS-FD",
                                      choices=SAMPLING_CODES)),
    kwargs={"location": "location_name", "gmeths": "method_codes"},
    file_kw="orient_file", input_dir_kw="input_dir", output_dir_kw="output_dir",
    outputs={"samples": "samp_file"},
    prepare=_azdip_naming,
    replaces=("samples",),
    extensions=(".dat", ".txt"),
    examples=(("../azdip_magic/azdip_magic_example.dat", {"location": "Iceland"}),),
    notes="Space-delimited 'sample azimuth dip strike dip' lines, azimuths already true north; the converter "
          "applies orientation convention 3 (lab arrow dip = 90 − dip) and takes bedding as strike and dip "
          "with the right-hand rule (dip direction = strike + 90). Writes samples only."))


# ----- Paleomagnetism.org collections --------------------------------------------------------

def _col_means(directory: str, values: dict) -> List[str]:
    """Site and location means of the fits the .col files hold, as Paleomagnetism.org made them
    (``ipmag.site_means_magic`` and ``ipmag.location_means_magic``: the stored directions, not fitted again)."""
    if not (values.get("site_means") or values.get("location_means")):
        return []
    from pmagpy import ipmag                     # heavy: only when asked for
    notes = []
    with contextlib.redirect_stdout(io.StringIO()) as printed:
        sites = ipmag.site_means_magic(dir_path=directory)
    if not len(sites):
        return ["no site means: no site has a line, or more than one plane, in geographic or tilt-corrected "
                "coordinates" + ("; " + printed.getvalue().strip() if printed.getvalue().strip() else "")]
    notes.append(f"site means: {len(sites)} (of {sites['site'].nunique()} sites, "
                 f"{sites['dir_comp_name'].nunique()} components), with VGPs where the site has a position")
    if values.get("location_means"):
        with contextlib.redirect_stdout(io.StringIO()):
            locations = ipmag.location_means_magic(dir_path=directory)
        poles = int(locations["pole_lat"].notna().sum()) if "pole_lat" in locations else 0
        notes.append(f"location means: {len(locations)}, {poles} with a pole")
    return notes


COL_SITES = Field("samp_con", "naming", "Sites from",
                  "Each .col file (collection) as a site, or the site read from the sample names.", default="",
                  choices=(("", "each .col file is a site"),))
NOT_SPECIFIED = "Not Specified"

_add(Format(
    "col", "Paleomagnetism.org (.col)", convert.col,
    fields=(
        Field("location", "text", "Location name", "The one location that holds every site of the study.",
              default="unknown"),
        COL_SITES,
        Field("demag", "choice", "Demagnetization type", "For specimens whose file gives none and whose step "
              "labels (20mT, 350C) do not show it.", default="",
              choices=(("", "the files say (stop if not)"), ("AF", "alternating field"), ("T", "thermal"))),
        Field("location_type", "choice", "Location type", "Of the study's location.", default="",
              choices=(("", "from the specimens (outcrop, section or region)"),),
              vocabulary="locations.location_type"),
        Field("lat", "float", "Latitude", "Of the specimens whose file gives no position."),
        Field("lon", "float", "Longitude", "Of the specimens whose file gives no position, east positive."),
        Field("age", "float", "Age (Ma)", "Of the specimens whose file gives no age."),
        Field("age_low", "float", "Age, lower bound (Ma)", "With the age."),
        Field("age_high", "float", "Age, upper bound (Ma)", "With the age."),
        Field("geologic_classes", "codes", "Geologic classes", "Of the samples and sites whose specimens give none.",
              default=NOT_SPECIFIED, vocabulary="sites.geologic_classes"),
        Field("geologic_types", "codes", "Geologic types", "Of the sites (Paleomagnetism.org has none).",
              default=NOT_SPECIFIED, vocabulary="sites.geologic_types"),
        Field("lithologies", "codes", "Lithologies", "Of the samples and sites whose specimens give none; "
              "left empty, MagIC asks for them at upload.", vocabulary="sites.lithologies"),
        Field("citations", "text", "Citation", "\"This study\", or the DOI of the publication.", default="This study"),
        Field("meth_code", "codes", "Sampling and orientation codes", "Added to the samples' method codes.",
              choices=SAMPLING_CODES),
        USER),
    finish_fields=(
        Field("site_means", "bool", "Site means",
              "Average the fits of each site, component and coordinate system (McFadden and McElhinny, 1988), "
              "with their VGPs, into sites.txt.", default=False),
        Field("location_means", "bool", "Location means and poles",
              "Average the site means into the location, with the pole of the VGPs (writes the site means too).",
              default=False)),
    finish=_col_means,
    together=True,
    extensions=(".col",),
    examples=(("col_magic/28E.col", {}), ("col_magic/NE02-Circ_subset.col", {"samp_con": "5", "site_means": True,
                                                                         "location_means": True})),
    notes="The collection files Paleomagnetism.org saves. Choose every file of the study: they are converted "
          "together, so a site can span files and one location holds them all. The fits made in "
          "Paleomagnetism.org become the specimens table; the site and location means are made from them "
          "as they are, not fitted again."))

