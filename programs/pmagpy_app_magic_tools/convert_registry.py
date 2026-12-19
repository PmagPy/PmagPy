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

    from pmagpy_app_magic_tools import convert_registry as reg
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
import csv
import importlib
import inspect
import io
import json
import math
import os
import re
import shutil
import tempfile
import traceback
from dataclasses import dataclass, field, replace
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
        when: ``(other field, values)``: the field applies only while the other
            field has one of ``values`` (for ``codes``, while any of them is
            chosen). A form shows it only then, and a value it holds otherwise
            is not passed to the converter (see :func:`applies`).
    """
    name: str
    kind: str
    label: str
    help: str = ""
    default: object = None
    required: bool = False
    choices: tuple = ()
    vocabulary: str = ""
    when: tuple = ()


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
        prepare_file: for a format converted one file at a time, the keyword
            arguments for one file, as ``prepare_file(path, values, kwargs)``: what
            the file itself shows (a PMD file exported by Remasoft). Raises
            :class:`NotConverted` for a file that must not be converted with the
            values given; what it prints goes to the log.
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
            are one study (a site may span files, one location holds them all). Files
            that stop the converter are left out and the rest converted (see
            :func:`_convert_together`).
        finish_fields: what the form also asks for ``finish`` (not passed to the converter).
        finish: run on the combined tables before they are written, as
            ``finish(directory, values)``; returns lines for the log. The
            directory holds every table the conversion writes.
        check: values the converter would misread, said before anything is
            converted: ``check(values)`` returns why, or ''.
        suggest: what the chosen files show of the settings, read without
            converting them: ``suggest(paths)`` returns ``(values, note)``, the
            values a form fills in where nobody has set them and a line saying
            what was read (an orientation file beside the data, names on every
            line).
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
    prepare_file: Optional[Callable[[str, dict, dict], dict]] = None
    replaces: Tuple[str, ...] = ()
    examples: Tuple[Tuple[str, dict], ...] = ()
    notes: str = ""
    together: bool = False
    finish_fields: Tuple[Field, ...] = ()
    finish: Optional[Callable[[str, dict], List[str]]] = None
    check: Optional[Callable[[dict], str]] = None
    suggest: Optional[Callable[[Sequence[str]], Tuple[Dict[str, object], str]]] = None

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
    warnings: List[str] = field(default_factory=list)         # what to look at in the result (see naming_warning)
    naming: str = ""                                          # how the names were read (see naming_note)
    replaced: List[str] = field(default_factory=list)         # what files converted again replaced (see convert_files)
    orientations: List[str] = field(default_factory=list)     # samples given more than one orientation (orientation_conflicts)
    joined: List[str] = field(default_factory=list)           # specimens of several files with cut names (joined_specimens)
    twice: List[str] = field(default_factory=list)            # specimens measured twice in the tables added to (measured_twice)


class NotConverted(ValueError):
    """A file the registry does not pass to its converter with the values given; the message says why."""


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
                    "sample must have the same orientation. If they do not, the conversion stops and lists them.",
                    default=0)
LAT = Field("lat", "float", "Latitude", "Site latitude in decimal degrees. Leave blank to fill in later.")
LON = Field("lon", "float", "Longitude", "Site longitude in decimal degrees, east positive.")
REPLICATES = ((True, "Keep replicate measurements"), (False, "Average replicate measurements"))
# Measurements are brought in as they are in the file: replicates are kept unless the analyst
# chooses to average them
NOAVE = Field("noave", "bool", "Replicate measurements", "Repeated measurements at the same step are kept as "
              "separate rows (the default, so that every measurement in the file is imported) or averaged into one.",
              default=True, choices=REPLICATES)
USER = Field("user", "text", "Analyst", "Written to the analysts column.")
LABFIELD = Field("labfield", "float", "Lab field (μT)", "DC field of the paleointensity or ARM steps; 0 for none.",
                 default=0)
# no default direction for the lab field: left blank, the converter takes it from the pTRMs of the data
PHI = Field("phi", "float", "Lab field declination", "In specimen coordinates. Leave blank to infer the direction "
            "from the data: the mean direction of the pTRMs gained at the in-field steps, or the nearest "
            "coordinate axis when within 15° of it. The conversion reports the direction it took.")
THETA = Field("theta", "float", "Lab field inclination", "In specimen coordinates (90: along +z, −90: along −z). "
              "Leave blank, with the declination, to infer the direction from the data.")
PEAKFIELD = Field("peakfield", "float", "Peak AF field (mT)", "For ARM acquisition steps.", default=0)
INSTRUMENT = Field("instrument", "text", "Instrument", "Name of the magnetometer, for the instrument_codes column.")
VOLUME = Field("volume", "float", "Specimen volume (cm³)", "Used to convert moment to magnetization.", default=12)
#: the JR6 converters read the type of a step labelled with a number alone from step_type
JR6_STEPS = Field("unlabelled_steps", "choice", "Steps labelled with a number alone",
                  "JR6 step labels give the type (NRM, A10, AD10, 10 mT; T100, TD100, 100 C). Steps labelled with a "
                  "number alone are read as this type.", default="",
                  choices=(("", "stop: the file does not give their type"), ("AF", "alternating field, mT"),
                           ("T", "thermal, °C")))
TIMEZONE = Field("timezone", "text", "Time zone", "Time zone of the measurement timestamps (e.g. US/Pacific).", default="UTC")

DEMAG_BLOCK = (LOCATION, SAMP_CON, SPECNUM, LAT, LON, NOAVE, USER)


# ----- running one -----------------------------------------------------------------------


def naming_code(value) -> str:
    """The ``samp_con`` string a converter wants from a form value: '1', '4-2', '7-3' …"""
    value = str(value or "1").strip()
    if value in ("4", "7"):
        raise ValueError(f"naming convention {value} needs the number of characters: '{value}-Z'")
    return value


def _blank(value) -> bool:
    """A value left out of a form: None, an empty string or an empty list (a number never is)."""
    return value is None or (isinstance(value, (str, list, tuple)) and len(value) == 0)


def applies(fmt: Format, f: Field, values: dict) -> bool:
    """Whether a field applies with these values: always, or while the field it depends on (``Field.when``)
    has one of the values named (any of them chosen, for ``codes``). A field it depends on that is left out
    of ``values`` takes its default."""
    if not f.when:
        return True
    name, wanted = f.when
    other = next((g for g in fmt.fields + fmt.finish_fields if g.name == name), None)
    value = values.get(name)
    if _blank(value) and other is not None:
        value = other.default
    if other is not None and not applies(fmt, other, values):
        return False
    if other is not None and other.kind == "codes":
        chosen = value.split(":") if isinstance(value, str) else list(value or ())
        return any(c in wanted for c in chosen)
    return value in wanted or str(value) in {str(w) for w in wanted}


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
        if not applies(fmt, f, values):
            continue
        value = values.get(f.name)
        if _blank(value):
            value = f.default
        if _blank(value):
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
            if fmt.prepare_file and not isinstance(input_path, (list, tuple)):
                kwargs = fmt.prepare_file(input_path, values, kwargs)
            result = fmt.function(**kwargs)
    except NotConverted as err:
        return False, str(err), log.getvalue()
    except Exception as err:                      # the converters raise on malformed files; say which
        log.write(traceback.format_exc())
        return False, unreadable(fmt, err), log.getvalue()
    ok, message = _normalise(result)
    return ok, message, log.getvalue()


def unreadable(fmt: Format, err: Exception) -> str:
    """What to say of a file a converter stopped on: that it is not laid out as the format is, in words.

    The converter's own exception (an ``IndexError`` from a short line, a ``ValueError`` from a
    word where a number goes) goes to the log, where :func:`run_one` writes the traceback.
    """
    return (f"not readable as a {fmt.label} file: the converter stopped on a line that is not laid out as in "
            f"{fmt.label} files. The conversion log has the converter's error.")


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
                  only: Optional[Sequence[str]] = None, replace: bool = False,
                  again: Sequence[str] = ()) -> ConversionResult:
    """Convert files (or one directory) with one converter and write the MagIC tables into ``dir_path``.

    Each input is converted on its own in a scratch directory (the inputs of a format
    that takes its files ``together`` in one call, leaving out any file that stops it,
    each named in ``ConversionResult.failed``); the tables are then
    combined (rows concatenated, exact duplicates dropped) into ``dir_path``'s
    ``measurements.txt``, ``specimens.txt`` … — replacing what is there, or adding
    to it when ``append`` is set. The tables are written all or nothing
    (:class:`~pmagpy_app_magic_tools.magic_project.StagedExport`): a failure part way leaves the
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
        again: with ``append``, the inputs the tables hold already (named as the
            log names them; :func:`already_converted` gives them), converted
            again: what they gave before is replaced rather than added to. In
            ``measurements`` the rows of the experiments the log says they wrote
            are removed (the experiments they write now, for a file the log
            recorded before it kept experiments), except experiments other
            files in the tables wrote too, which are kept and named in
            ``ConversionResult.replaced``. In ``specimens``, ``samples``,
            ``sites`` and ``locations`` their new rows replace the earlier rows
            of the same names, as :func:`_replace_reconverted` says: rows
            holding a result (a fit, a mean, a tensor) are kept, and so is a
            value entered since in a column the new rows leave blank.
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
    if again and not append:
        raise ValueError("again adds to the tables: it needs append")
    missing = [t for t in fmt.needs if not os.path.exists(os.path.join(magic_dir, f"{t}.txt"))]
    if missing:
        return ConversionResult(False, f"{fmt.label} needs {', '.join(missing)}.txt in the folder first"
                                       f".{' ' + fmt.notes if fmt.notes else ''}")
    refused = fmt.check(values) if fmt.check else ""
    if refused:
        return ConversionResult(False, refused)
    scratch = tempfile.mkdtemp(prefix="pmagpy_convert_")
    logs, failed, per_table = [], [], {t: [] for t in MAGIC_TABLES}
    outputs: List[Tuple[List[str], str]] = []      # (the log's names of a unit's files, the unit's output folder)
    replaced: List[str] = []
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
            if isinstance(path, list) and len(path) > 1:
                ok, message, log, path, left_out = _convert_together(fmt, path, values, out, magic_dir, say)
                failed.extend(left_out)
                names = [os.path.basename(p) for p in path]
            else:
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
            outputs.append((_unit_names(fmt, path, dir_path, source, only), out))
        written_by: Dict[str, set] = {}             # the log's name of a file → the experiments its unit wrote
        for unit_names, out in outputs:
            experiments = _names_in(os.path.join(out, "measurements.txt"), "experiment")
            for name in unit_names:
                written_by.setdefault(name, set()).update(experiments)
        tables, removed = {}, []
        orientations: List[str] = []
        joined = joined_specimens(outputs) if not fmt.together else []
        levels = {t: pd.concat([_read(p) for p in per_table[t]]) for t in ("specimens", "samples") if per_table[t]}
        doubt, naming = naming_warning(fmt, levels), naming_note(levels)
        again_names: Dict[str, Tuple[set, set]] = {}
        still_given: Dict[str, set] = {}            # names the measurements of other files still reach
        twice: List[str] = []
        if append and not again and per_table["measurements"] and os.path.exists(os.path.join(dir_path, "measurements.txt")):
            twice = measured_twice(os.path.join(dir_path, "measurements.txt"), per_table["measurements"])
        if append:
            # only the tables this conversion adds to: the others (ages, criteria, a contribution's own
            # tables) are not rewritten
            for table in MAGIC_TABLES:
                existing = os.path.join(dir_path, f"{table}.txt")
                if not (per_table[table] and os.path.exists(existing)):
                    continue
                if again and table == "measurements":
                    existing, note, measured = _without_reconverted(existing, scratch, read_conversions(dir_path),
                                                                    set(again), written_by)
                    replaced.extend(note)
                    still_given = _reached(dir_path, measured)
                per_table[table].insert(0, existing)
            for table in LEVEL_TABLES if again else ():
                if len(per_table[table]) < 2 or table in fmt.replaces or \
                        per_table[table][0] != os.path.join(dir_path, f"{table}.txt"):
                    continue
                names = set().union(*(_names_in(os.path.join(out, f"{table}.txt"), table[:-1])
                                      for unit_names, out in outputs if set(unit_names) & set(again)))
                shared = names & still_given.get(table, set())
                if names:
                    again_names[table] = (names - shared, shared)
            for note in replaced:
                say(note)
                logs.append(note)
        if any(per_table.values()):
            from pmagpy_app_magic_tools.magic_project import StagedExport
            say("Combining the tables …")
            notes: List[str] = []
            with StagedExport(dir_path, backup=backup, originals=True, replace_tables=replace) as stage:
                tables = combine_tables(per_table, stage.dir, replaces=fmt.replaces, warnings=notes, again=again_names)
                if "samples" not in fmt.replaces:
                    orientations = orientation_conflicts(os.path.join(stage.dir, "samples.txt"), outputs)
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
            if orientations:
                logs.append(f"samples with more than one orientation ({len(orientations)}):\n" + "\n".join(orientations))
            if joined:
                logs.append(f"specimens read from several files ({len(joined)}):\n" + "\n".join(joined))
            if twice:
                logs.append(f"specimens whose measurements were in the tables already ({len(twice)}):\n" + "\n".join(twice))
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    n_ok = len(inputs) - len(failed)
    if n_ok == 0:
        message = f"Nothing converted: {failed[0][1]}" if len(failed) == 1 else f"None of the {len(inputs)} files converted."
        return ConversionResult(False, message, "\n".join(logs), tables, failed, removed)
    read = only or directory_inputs(fmt, inputs[0]) if fmt.takes_directory else inputs
    what = f"{n_ok} of {len(inputs)} files" if failed else (f"{len(read)} files" if len(read) > 1 else os.path.basename(read[0]))
    message = f"{what} converted · {describe_tables(tables)}" + (f" · {len(failed)} failed" if failed else "")
    result = ConversionResult(True, message, "\n".join(logs), tables, failed, removed, [doubt] if doubt else [], naming,
                              replaced, orientations, joined, twice)
    if record and tables:
        if source:
            names = [os.path.join(source, n) for n in only]
        elif fmt.takes_directory:
            names = [n if not os.path.isfile(os.path.join(inputs[0], n)) else os.path.join(inputs[0], n)
                     for n in directory_inputs(fmt, inputs[0])]
        else:
            names = [p for p in inputs if os.path.basename(p) not in {f for f, _ in failed}]
        record_conversion(dir_path, fmt.key, names, values, append=append, tables=tables,
                          failed=[f for f, _ in failed], label=fmt.label, experiments=written_by)
    return result


def _named_in(message: str, paths: Sequence[str]) -> List[str]:
    """The paths whose file name a converter's message names."""
    return [p for p in paths
            if re.search(r"(?<![\w.-])" + re.escape(os.path.basename(p)) + r"(?![\w-])", message)]


def _convert_together(fmt: Format, paths: List[str], values: dict, out: str, magic_dir: str,
                      say: Callable[[str], None]) -> Tuple[bool, str, str, List[str], List[Tuple[str, str]]]:
    """Convert files that go to one call of the converter, leaving out those that stop it.

    A converter that takes its files together stops at the first file it cannot convert. When it does,
    each file is converted on its own, and the files that share a specimen with another are converted
    together, as a group: a file that fails on its own, or a group that fails (two files holding one
    specimen with different measurements), is left out with the converter's reason (in a group, the
    files the reason names, or else all of them). The rest are converted together again, leaving out
    any file a further stop names.

    Returns:
        (ok, message, log, the paths converted, [(file name, reason) of the files left out]).
    """
    ok, message, log = run_one(fmt, paths, values, out, magic_dir)
    if ok:
        return ok, message, log, paths, []
    say(f"Stopped: {message[:160].rstrip('.')}. Converting each file separately to find the ones that cannot be "
        f"converted …")
    left: Dict[str, str] = {}
    specimens: Dict[str, set] = {}
    alone = out + "_alone"
    try:
        for k, path in enumerate(paths):
            folder = os.path.join(alone, str(k))
            os.makedirs(folder)
            ok_one, why, _ = run_one(fmt, [path], values, folder, magic_dir)
            if not ok_one:
                left[path] = why or "the converter reported failure"
                continue
            specimens[path] = (_names_in(os.path.join(folder, "measurements.txt"), "specimen")
                               or _names_in(os.path.join(folder, "specimens.txt"), "specimen"))
        holders: Dict[str, List[str]] = {}
        for path, names in specimens.items():
            for name in names:
                holders.setdefault(name, []).append(path)
        groups: List[set] = []
        for together in holders.values():
            if len(together) < 2:
                continue
            joined = [g for g in groups if g & set(together)]
            merged = set(together).union(*joined)
            groups = [g for g in groups if not g & set(together)] + [merged]
        for k, group in enumerate(groups):
            group = [p for p in paths if p in group]
            folder = os.path.join(alone, f"group{k}")
            os.makedirs(folder)
            ok_group, why, _ = run_one(fmt, group, values, folder, magic_dir)
            if not ok_group:
                for path in _named_in(why, group) or group:
                    left[path] = why or "the converter reported failure"
    finally:
        shutil.rmtree(alone, ignore_errors=True)
    stops = [f"Stopped: {message}", f"{len(left)} of the {len(paths)} files cannot be converted (listed in the "
                                    f"result); the others were converted together again."]
    rest = [p for p in paths if p not in left]
    while rest:
        shutil.rmtree(out, ignore_errors=True)
        os.makedirs(out)
        ok, message, log = run_one(fmt, rest, values, out, magic_dir)
        if ok:
            break
        named = _named_in(message, rest)
        if not named:
            break
        stops.append(f"Stopped: {message}")
        for path in named:
            left[path] = message
        rest = [p for p in rest if p not in named]
    if not rest:
        ok, message, log = False, next(iter(left.values()), message), ""
    stops += [why if why.startswith(os.path.basename(p)) else f"{os.path.basename(p)}: {why}" for p, why in left.items()]
    log = "\n".join(stops) + "\n" + log
    return ok, message, log, rest, [(os.path.basename(p), why) for p, why in left.items()]


ORIENTATION_KEYS = ("azimuth", "dip", "bed_dip_direction", "bed_dip")


def _orientation(row) -> Tuple[float, ...]:
    """A samples row's azimuth, dip, bed dip direction and bed dip; nan where blank."""
    values = []
    for key in ORIENTATION_KEYS:
        try:
            values.append(float(row.get(key, "")))
        except (TypeError, ValueError):
            values.append(float("nan"))
    return tuple(values)


def _same_orientation(a: Sequence[float], b: Sequence[float], tolerance: float) -> bool:
    """Whether two orientations agree in every value both give (angles compared round the circle)."""
    return all(abs((x - y + 180.) % 360. - 180.) <= tolerance for x, y in zip(a, b) if x == x and y == y)


def _orientation_text(values: Sequence[float]) -> str:
    """'azimuth 138, dip 10, bed 340/11' (the parts given)."""
    azimuth, dip, bed_dip_direction, bed_dip = values
    parts = []
    if azimuth == azimuth or dip == dip:
        parts.append(f"azimuth {azimuth:g}, dip {dip:g}")
    if bed_dip_direction == bed_dip_direction or bed_dip == bed_dip:
        parts.append(f"bed {bed_dip_direction:g}/{bed_dip:g}")
    return ", ".join(parts)


def orientation_conflicts(samples: str, outputs: Sequence[Tuple[List[str], str]], tolerance: float = 0.1) -> List[str]:
    """Samples given more than one orientation, one line each, with the files that gave each orientation.

    Rows of one sample with the same orientation method (their SO- codes) must agree in azimuth, dip and
    bedding: files converted one at a time can each hold a sample (a specimen measured in two runs, AF and
    thermal specimens of one core) with an orientation of their own, and the tables combined keep both rows.
    Rows of different methods (a magnetic and a sun compass azimuth) may differ.

    Args:
        samples: the combined samples table.
        outputs: (the files of a unit of the conversion, the folder its tables were written to), as
            :func:`convert_files` keeps them; an orientation no unit wrote was in the tables already.
        tolerance: degrees within which two values are the same.
    """
    if not os.path.exists(samples):
        return []
    df = _read(samples)
    if "sample" not in df or not set(ORIENTATION_KEYS) & set(df):
        return []
    sources: Dict[Tuple[str, str], List[str]] = {}
    for unit_names, out in outputs:
        path = os.path.join(out, "samples.txt")
        if not os.path.exists(path):
            continue
        for _, row in _read(path).iterrows():
            files = sources.setdefault((row["sample"], _orientation_text(_orientation(row))), [])
            files.extend(os.path.basename(n) for n in unit_names if os.path.basename(n) not in files)
    codes = df.get("method_codes", pd.Series("", index=df.index)).map(
        lambda text: ":".join(sorted(c.strip() for c in str(text).split(":") if c.strip().startswith("SO-"))))
    lines = []
    for (sample, _), rows in df.groupby([df["sample"], codes], sort=False):
        distinct: List[Tuple[float, ...]] = []
        for _, row in rows.iterrows():
            values = _orientation(row)
            if all(v != v for v in values) or any(_same_orientation(values, d, tolerance) for d in distinct):
                continue
            distinct.append(values)
        if len(distinct) > 1:
            parts = []
            for values in distinct:
                text = _orientation_text(values)
                files = sources.get((sample, text)) or ["the tables already there"]
                parts.append(f"{text} ({', '.join(files[:3])}{' …' if len(files) > 3 else ''})")
            lines.append(f"{sample}: {'; '.join(parts)}")
    return lines


def joined_specimens(outputs: Sequence[Tuple[List[str], str]]) -> List[str]:
    """Specimens read from several files whose names begin with the specimen's name, one line each.

    The 2G software keeps 8 characters of a name (Remasoft keeps them too): GTX080101A.dat and
    GTX080102A.dat both hold GTX08010, and converted one file at a time they become one specimen.

    Args:
        outputs: (the files of a unit of the conversion, the folder its tables were written to), as
            :func:`convert_files` keeps them; only units of one file count.
    """
    files: Dict[str, List[str]] = {}
    for unit_names, out in outputs:
        if len(unit_names) != 1:
            continue
        name = os.path.basename(unit_names[0])
        for specimen in (_names_in(os.path.join(out, "measurements.txt"), "specimen")
                         or _names_in(os.path.join(out, "specimens.txt"), "specimen")):
            files.setdefault(specimen, []).append(name)
    lines = []
    for specimen, names in files.items():
        stems = {os.path.splitext(n)[0] for n in names}
        if len(stems) > 1 and all(len(s) > len(specimen) and s.upper().startswith(specimen.upper()) for s in stems):
            lines.append(f"{specimen}: {', '.join(names[:4])}{' …' if len(names) > 4 else ''}")
    return lines


def measured_twice(existing: str, new: Sequence[str], share: float = 0.5) -> List[str]:
    """Specimens whose new measurements are, for the most part, in the measurements table already: the tables
    added to hold the same measurements from elsewhere (tables made from these files before, by another program).

    A measurement is the same when the specimen, the direction (to 0.1 degree) and the moment (to 0.1 percent)
    are. Another experiment on a specimen already in the tables (hysteresis of a demagnetized specimen) is not one.

    Args:
        existing: the measurements table added to.
        new: the measurements tables the conversion wrote.
        share: the part of a specimen's new measurements that must be there already.
    """
    def keys(df: pd.DataFrame) -> pd.DataFrame:
        out = pd.DataFrame({"specimen": df.get("specimen", pd.Series(dtype=str)).astype(str)})
        for col, digits in (("dir_dec", 1), ("dir_inc", 1)):
            out[col] = pd.to_numeric(df.get(col), errors="coerce").round(digits)
        moment = pd.to_numeric(df.get("magn_moment"), errors="coerce")
        out["moment"] = moment.apply(lambda m: float(f"{m:.3g}") if m == m else m)
        return out.dropna(subset=["dir_dec", "dir_inc"])

    try:
        before = keys(_read(existing))
        after = pd.concat([keys(_read(p)) for p in new if os.path.exists(p)], ignore_index=True)
    except (OSError, ValueError, KeyError):
        return []
    if not len(before) or not len(after):
        return []
    known = set(map(tuple, before.astype(str).itertuples(index=False)))
    after["there"] = [tuple(r) in known for r in after.astype(str).itertuples(index=False)]
    found = after.groupby("specimen")["there"].mean()
    return sorted(found[found >= share].index)


#: the tables of named things a conversion writes besides measurements
LEVEL_TABLES = ("specimens", "samples", "sites", "locations")


def _unit_names(fmt: Format, path, dir_path: str, source: str = "", only: Optional[Sequence[str]] = None) -> List[str]:
    """How the log names the files of one unit of a conversion (a file, the files converted together, or a
    directory), as :func:`convert_files` passes them to :func:`record_conversion`."""
    if source:
        return [log_name(os.path.join(source, n), dir_path) for n in only or ()]
    if fmt.takes_directory:
        return [log_name(os.path.join(path, n), dir_path) if os.path.isfile(os.path.join(path, n)) else n
                for n in directory_inputs(fmt, path)]
    return [log_name(p, dir_path) for p in (path if isinstance(path, list) else [path])]


def _names_in(path: str, column: str) -> set:
    """The values of one column of a MagIC table file (blanks left out); empty when there is no such file or column."""
    if not os.path.exists(path):
        return set()
    df = _read(path)
    if column not in df:
        return set()
    return {v for v in df[column] if v.strip()}


def _without_reconverted(existing: str, scratch: str, entries: Sequence[dict], again: set,
                         written_by: Dict[str, set]) -> Tuple[str, List[str], set]:
    """The measurements table ``existing`` without the rows of the files converted again: the path of a
    copy in ``scratch`` without them (``existing`` itself when nothing is removed), what was done, and
    the specimens the measurements left still have.

    A file's rows are those of the experiments the log says it wrote (:func:`record_conversion`), in
    the entries that account for the tables; for a file the log recorded before it kept experiments,
    those the file writes now. An experiment another file in the tables wrote too is kept.
    """
    recorded: Dict[str, set] = {}
    for entry in conversion_sources(entries):
        for name, experiments in (entry.get("experiments") or {}).items():
            recorded.setdefault(name, set()).update(experiments)
    remove = set()
    for name in again:
        remove |= recorded[name] if name in recorded else written_by.get(name, set())
    shared = remove & set().union(*(e for n, e in recorded.items() if n not in again))
    remove -= shared
    notes = []
    if shared:
        notes.append(f"kept the earlier measurements of {len(shared)} experiment(s) that other files in the "
                     f"tables gave too: {', '.join(sorted(shared)[:5])}{' …' if len(shared) > 5 else ''}")
    old = _read(existing)
    measured = lambda df: {v for v in df["specimen"] if v.strip()} if "specimen" in df else set()
    if not remove or "experiment" not in old:
        return existing, notes, measured(old)
    gone = old["experiment"].isin(remove)
    if not gone.any():
        return existing, notes, measured(old)
    from pmagpy_app_magic_tools.magic_project import magic_write
    kept = os.path.join(scratch, "measurements_before.txt")
    with contextlib.redirect_stdout(io.StringIO()):
        magic_write(kept, old[~gone].replace("", pd.NA), "measurements")
    notes.insert(0, f"replaced what {', '.join(sorted(again))} gave before: {int(gone.sum()):,} measurements "
                    f"of {old.loc[gone, 'experiment'].nunique():,} experiments")
    return kept, notes, measured(old[~gone])


def _reached(dir_path: str, specimens: set) -> Dict[str, set]:
    """``specimens`` and the samples, sites and locations they belong to, by the tables in ``dir_path``."""
    reached = {"specimens": set(specimens)}
    for table, parent in (("specimens", "samples"), ("samples", "sites"), ("sites", "locations")):
        path = os.path.join(dir_path, f"{table}.txt")
        df = _read(path) if os.path.exists(path) else pd.DataFrame()
        key, up = table[:-1], parent[:-1]
        if key not in df or up not in df:
            reached[parent] = set()
            continue
        reached[parent] = {v for v in df.loc[df[key].isin(reached[table]), up] if v.strip()}
    return reached


def _read(path: str) -> pd.DataFrame:
    """A MagIC table file, every value as text."""
    return pd.read_csv(path, sep="\t", header=1, dtype=str, keep_default_na=False)


def _rows(path: str) -> int:
    """The number of rows of a MagIC table file."""
    return len(_read(path))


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
                      failed: Sequence[str] = (), label: str = "",
                      experiments: Optional[Dict[str, set]] = None) -> str:
    """Append one conversion to ``dir_path``'s :data:`CONVERSION_LOG` and return the log's path.

    The log is a JSON list, oldest first; each entry has ``when`` (local time,
    ISO 8601 to the second), ``format`` (a registry key, or ``"magic"`` for an
    unpacked contribution file), ``label``, ``files`` (names relative to the
    directory; the file's own name for one kept elsewhere), ``stamps`` (per
    file that could be read: its ``size``, ``mtime`` and ``sha1``), ``values``
    (the fields the converter was given, blanks left out), ``append``,
    ``tables`` (rows written per table), ``failed`` (the files that did
    not convert) and ``experiments`` (per file, the experiments the
    measurements it gave belong to; what a conversion of it again replaces). A conversion that replaced the tables makes the earlier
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
    if experiments:
        entry["experiments"] = {n: sorted(e) for n, e in experiments.items() if n in names}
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


#: the fields that say which specimens make a sample and which samples a site, under every format's name for them
NAMING_FIELDS = ("samp_con", "specnum", "sample_nc_how", "sample_nc_n", "site_nc_how", "site_nc_n", "samp_name_con",
                 "samp_name_chars", "samp_num_chars", "site_name_con", "site_name_chars", "site_num_chars")
#: the fields whose defaults shape the tables: the grouping, the place, what the steps are, the orientation and the units
SHAPING_FIELDS = NAMING_FIELDS + ("location", "or_con", "codelist", "experiment", "meth_code", "unlabelled_steps",
                                  "demag", "volume", "actual_volume",
                                  "norm", "mass_or_vol", "units", "moment_units", "azimuth_declination",
                                  "bedding_declination", "dec_corr")


def _hierarchy(levels: Dict[str, pd.DataFrame]) -> Optional[pd.DataFrame]:
    """specimen, sample and site of each specimen a conversion wrote; None where it wrote no such tables."""
    specimens, samples = levels.get("specimens"), levels.get("samples")
    if specimens is None or samples is None or not {"specimen", "sample"} <= set(specimens) or \
            not {"sample", "site"} <= set(samples):
        return None
    sites = samples.drop_duplicates("sample").set_index("sample")["site"]
    out = specimens[["specimen", "sample"]].drop_duplicates()
    return out.assign(site=out["sample"].map(sites).fillna(""))


def naming_note(levels: Dict[str, pd.DataFrame]) -> str:
    """How the names were read, to compare with how they are built: the number of specimens, samples and sites,
    and one specimen with its sample and site. '' for a conversion that made no such tables."""
    names = _hierarchy(levels)
    if names is None or not len(names):
        return ""
    counts = ", ".join(f"{n:,} {level}{'s' if n != 1 else ''}" for level in ("specimen", "sample", "site")
                       for n in [names[level].nunique()])
    first = names.iloc[0]
    return f"{counts}. Example: specimen {first['specimen']}, sample {first['sample']}, site {first['site'] or '(none)'}."


_SPECIMEN_LETTER = re.compile(r"^\d+[A-Za-z]$")       # a sample number and one specimen letter: 1a, 12b


def naming_from_names(names: Sequence[str]) -> Dict[str, object]:
    """The sample naming convention and specimen characters that specimen names read as, when they leave no doubt.

    Every name split in two at one dash gives convention 2 (``XXXX-YY``), at one dot convention 3 (``XXXX.YY``).
    When the part after it is a number and one letter in every name (``PI47-1a``), that letter is the
    specimen's: one specimen character. Names with no separator, or with more than one, are not read: from
    the names alone the other conventions cannot be told apart.

    Returns:
        ``{"samp_con": ..., "specnum": ...}``, or ``{}``.
    """
    names = [n.strip() for n in names if n and n.strip()]
    if not names:
        return {}
    for separator, code in (("-", "2"), (".", "3")):
        other = "." if separator == "-" else "-"
        parts = [n.split(separator) for n in names]
        if all(len(p) == 2 and p[0] and p[1] and other not in n for p, n in zip(parts, names)):
            letter = all(_SPECIMEN_LETTER.match(p[1]) for p in parts)
            return {"samp_con": code, "specnum": 1 if letter else 0}
    return {}


def lsq_beside(sam_path: str) -> str:
    """The PaleoMag .LSQ file of a CIT .sam file: the one of the same name in its folder (any case of the
    extension, with or without the hyphen that ends many .sam names), or else the only .LSQ file there; '' if none."""
    folder = os.path.dirname(sam_path) or "."
    stem = os.path.splitext(os.path.basename(sam_path))[0].lower()
    try:
        lsqs = sorted(n for n in os.listdir(folder) if n.lower().endswith(".lsq") and not n.startswith("._"))
    except OSError:
        return ""
    same = [n for n in lsqs if os.path.splitext(n)[0].lower() in (stem, stem.rstrip("-"))]
    if same:
        return os.path.join(folder, same[0])
    return os.path.join(folder, lsqs[0]) if len(lsqs) == 1 else ""


def sam_problem(path: str) -> str:
    """Why a .sam file is not a CIT index, in words; '' when it reads as one.

    A CIT index is an optional ``CIT`` line, a line naming the site, a line with the
    site latitude, longitude and declination correction, then one specimen name a line.
    """
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            lines = [line for line in fh.read().replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    except OSError as err:
        return f"could not be read ({err.strerror or err})"
    while lines and not lines[-1].strip():
        lines.pop()
    if lines and lines[0].strip() == "CIT":
        lines = lines[1:]
    if len(lines) < 2 or not lines[0].strip():
        return ("the .sam file is not a CIT index, which has a line naming the site, a line with the site "
                "latitude, longitude and declination correction, then the specimen file names")
    numbers = lines[1].split()[:3]
    try:
        readable = len(numbers) == 3 and all(math.isfinite(float(x)) for x in numbers)
    except ValueError:
        readable = False
    if not readable:
        return ("the second line of the .sam file is not the site latitude, longitude and declination correction "
                f"(it reads “{lines[1].strip()[:40]}”)")
    if not any(line.strip() for line in lines[2:]):
        return "the .sam file lists no specimen files below its header"
    return ""


def _cit_file(path: str, values: dict, kwargs: dict) -> dict:
    """For one .sam file: passed to the converter only when it reads as a CIT index (:func:`sam_problem`),
    with the .LSQ file of its fits (``lsq_beside``) when the form asks for them; the form's ``lsq_file``
    is a yes or no."""
    problem = sam_problem(path)
    if problem:
        raise NotConverted(problem)
    kwargs = dict(kwargs)
    wanted = kwargs.pop("lsq_file", True)
    if wanted is True or str(wanted).lower() == "true":
        lsq = lsq_beside(path)
        if lsq:
            kwargs["lsq_file"] = lsq
    return kwargs


def specimen_names(fmt: Format, paths: Sequence[str]) -> List[str]:
    """The specimen names in lab files, where they can be read without converting them; [] otherwise.

    CIT: the names a .sam index file lists below its two header lines. Utrecht: the first field of the line
    after the file's first line and after each 9999 that ends a specimen.
    """
    names: List[str] = []
    if fmt.key not in ("cit", "utrecht"):
        return names
    for path in paths:
        if fmt.key == "cit" and not path.lower().endswith(".sam"):
            continue
        try:
            with open(path, encoding="utf-8", errors="replace") as fh:
                lines = fh.read().splitlines()
        except OSError:
            continue
        if fmt.key == "cit":
            names += [line.split()[0] for line in lines[2:] if line.strip()]
            continue
        lines = [line for line in lines[1:] if line.strip()]
        names += [line.split(",")[0].strip(' "') for previous, line in zip(["9999"] + lines, lines)
                  if previous.split(",")[0].strip() == "9999" and line.split(",")[0].strip() not in ("9999", "END")]
    return names


def suggest_naming(fmt: Format, paths: Sequence[str]) -> Tuple[Dict[str, object], str]:
    """The naming settings the files' specimen names read as (:func:`naming_from_names`), and an example name.

    ``({}, "")`` for a format that is not asked how its names are read, or names that leave doubt.
    """
    asked = {f.name for f in fmt.fields}
    if not {"samp_con", "specnum"} <= asked:
        return {}, ""
    names = specimen_names(fmt, paths)
    settings = naming_from_names(names)
    return (settings, names[0]) if settings else ({}, "")


def naming_warning(fmt: Format, levels: Dict[str, pd.DataFrame]) -> str:
    """What to say when every specimen became its own sample and its own site, the usual sign of a naming
    convention that does not fit the names; '' otherwise.

    One specimen per sample, or one sample per site, is common; both at once for a whole study seldom is.
    Nothing is said of a single specimen, or of a format that is not asked how its names are read.

    Args:
        fmt: the format converted.
        levels: the tables the conversion wrote; ``specimens`` and ``samples`` are looked at.
    """
    if not any(f.name in NAMING_FIELDS for f in fmt.fields):
        return ""
    names = _hierarchy(levels)
    if names is None:
        return ""
    n = {names[level].nunique() for level in names}
    if len(n) > 1 or n == {1} or n == {0}:
        return ""
    settings = ", ".join(f"“{f.label}”" for f in fmt.fields if f.name in NAMING_FIELDS and f.label[0] != "…")
    return (f"Each of the {n.pop()} specimens was assigned its own sample and its own site. If sites include "
            f"several specimens, adjust {settings}.")


def printed_warnings(log: str) -> List[Tuple[str, int]]:
    """The converters' own warnings (``-W-`` or ``Warning:``) in a conversion's log, the most frequent first, with how many
    there are of each: those that differ only in their numbers, or in the file they name, are one."""
    alike: Dict[str, List[str]] = {}
    for line in log.splitlines():
        found = re.match(r"\s*(-W-|warning:)\s*(.+)", line, re.IGNORECASE)
        if found:
            text = found.group(2).strip()
            alike.setdefault(re.sub(r"\d+(\.\d+)?[a-z]?", "#", re.sub(r"^\S+: ", "", text)), []).append(text)
    return sorted(((texts[0], len(texts)) for texts in alike.values()), key=lambda pair: -pair[1])


#: what a converter's message says for a script's user only
_SCRIPT_ONLY = (", or a dictionary of specimen names",)


def plain(fmt: Format, text: str) -> str:
    """A converter's message in the form's words: a keyword setting it names (``bak=True``,
    ``codelist='AF'``, ``demag="T"``) becomes the form's field and choice (“Backfield (IRM) curve”,
    “Lab protocols” set to AF demagnetization)."""
    for phrase in _SCRIPT_ONLY:
        text = text.replace(phrase, "")
    for f in fmt.fields + fmt.finish_fields:
        def says(match, f=f):
            raw = match.group(1).strip("'\"")
            if f.kind == "bool":
                value = raw == "True"
                if not f.choices:
                    return f"“{f.label}”" if value else f"“{f.label}” unchecked"
                return f"“{f.label}” set to {shown_value(f, value)}"
            return f"“{f.label}” set to {shown_value(f, raw)}"
        keyword = re.escape(fmt.keyword(f.name))
        text = re.sub(rf"(?<![\w.]){keyword}=(True|False|'[^']*'|\"[^\"]*\"|[\w.:-]*\w)", says, text)
    return text


def shown_value(f: Field, value) -> str:
    """A field's value as the form words it: the label of a choice, the pattern of a naming convention."""
    if value in (None, "", [], ()) and not any(v == value for v, _ in f.choices):
        return "none given"
    if f.kind in ("choice", "bool", "codes", "naming") and not isinstance(value, (list, tuple)):
        patterns = {code: f"{code} · {label.split(' — ')[0]}" for code, label in NAMING_CONVENTIONS}
        labels = {**(patterns if f.kind == "naming" else {}), **{str(v): label for v, label in f.choices}}
        if f.kind == "codes":
            return ", ".join(labels.get(v, v) for v in str(value).split(":"))
        return labels.get(str(value), str(value))
    return ", ".join(map(str, value)) if isinstance(value, (list, tuple)) else f"{value:g}" if isinstance(value, float) else str(value)


def defaults_used(fmt: Format, values: dict, given: Optional[Sequence[str]] = None) -> List[Tuple[str, str]]:
    """(label, value) of the fields that shape the result (:data:`SHAPING_FIELDS`) and were left at their default.

    Args:
        fmt: the format.
        values: canonical field name → value, as :func:`convert_files` takes them.
        given: the names of the fields someone set, for a form, whose ``values`` hold the defaults too
            (``Form.touched``). Without it, the fields with a value in ``values`` count as set.
    """
    if given is None:
        given = [name for name, value in values.items() if value not in (None, "", [], ())]
    return [(f.label, shown_value(f, f.default)) for f in fmt.fields
            if f.name in SHAPING_FIELDS and f.name not in given and not f.required and applies(fmt, f, values)
            and not (f.name == "meth_code" and f.kind == "codes")                   # orientation codes, not a protocol
            and f.label[0] != "…"]                                                  # the N of the choice before it


def tables_written(fmt: Format) -> List[str]:
    """The MagIC tables a format's converter writes, in the data model's order."""
    params = inspect.signature(fmt.function).parameters
    return [t for t in MAGIC_TABLES if t in fmt.outputs and (fmt.outputs[t] is None or fmt.outputs[t] in params)]


def describe_tables(tables: Dict[str, int]) -> str:
    """'309 measurements' when there are any; otherwise the level tables written ('18 samples · 5 sites')."""
    if "measurements" in tables:
        return f"{tables['measurements']:,} measurements"
    return " · ".join(f"{n:,} {t if n != 1 else t[:-1]}" for t, n in tables.items()) or "no tables"


def combine_tables(per_table: Dict[str, List[str]], dir_path: str, replaces: Sequence[str] = (),
                   warnings: Optional[list] = None,
                   again: Optional[Dict[str, Tuple[set, set]]] = None) -> Dict[str, int]:
    """Concatenate each table's files into ``dir_path/<table>.txt``; returns rows per table written.

    Exact duplicate rows are dropped and a row that only names something yields to a
    fuller row naming it. In the tables named by ``replaces`` (see
    :attr:`Format.replaces`) the last file naming a sample or site replaces the rows
    earlier files wrote for it. In a table named in ``again``, whose first file is the
    table already in the directory, the two sets of names are those files converted
    again write: names whose earlier rows the new rows replace, and names other
    files give too, whose earlier rows are kept (:func:`_replace_reconverted`). What the writer had to change (a tab or a line
    break inside a value) is added to ``warnings``.
    """
    from pmagpy_app_magic_tools.magic_project import magic_write
    written = {}
    for table, paths in per_table.items():
        if not paths:
            continue
        frames = [_read(p) for p in paths]
        df = pd.concat(frames, ignore_index=True, sort=False).replace("", pd.NA)
        if table in replaces:
            df["_file"] = [i for i, frame in enumerate(frames) for _ in range(len(frame))]
            df = _replace_by_name(df, table)
        elif again and again.get(table):
            df["_file"] = [i for i, frame in enumerate(frames) for _ in range(len(frame))]
            df = _replace_reconverted(df, table, *again[table], warnings=warnings)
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


def result_columns(table: str) -> List[str]:
    """The columns of ``table`` that hold a result rather than a description: a direction, an intensity, a
    tensor, a hysteresis or remanence parameter, a VGP or pole, and the steps a fit used (the data model's
    groups)."""
    from pmagpy_app_magic_tools import magic_metadata as mm
    return [c.name for c in mm.columns(table).values()
            if c.group in RESULT_GROUPS or (c.group or "").startswith("Paleointensity")]


#: the data model's groups of columns that hold a result (see result_columns)
RESULT_GROUPS = ("Direction", "Directional Statistics", "Magnetization", "Measurement Parameters", "Critical Temperature",
                 "Anisotropy", "Hysteresis", "Remanence", "Susceptibility", "VGP", "VDM", "VADM", "Pole", "PDM",
                 "PADM", "Paleoposition")


def _replace_reconverted(df: pd.DataFrame, table: str, names: set, shared: set = frozenset(),
                         warnings: Optional[list] = None) -> pd.DataFrame:
    """The rows of files converted again replace the table's earlier rows of the same names.

    ``df`` is the table already in the directory (``_file`` 0) followed by the
    files just converted. For each of ``names`` and ``shared`` that the new files
    write, a column the new rows leave blank takes the value of the earlier rows
    that hold no result (:func:`result_columns`), except the orientation columns:
    metadata entered since the first conversion is kept. Those earlier rows are
    then dropped for ``names``; for ``shared``, names other files in the table
    give too, they are kept (a new row the same as one of them is then a
    duplicate; a shared name whose new rows differ from its earlier ones is named
    in ``warnings``). Earlier rows holding a result -- a fit, a mean, a tensor --
    are kept as they are. Row order is preserved.
    """
    key = table[:-1]
    if key not in df:
        return df.drop(columns="_file")
    results = [c for c in result_columns(table) if c in df]
    has_result = df[results].notna().any(axis=1) if results else pd.Series(False, index=df.index)
    new = df["_file"] > 0
    written = set(df.loc[new, key])
    earlier = ~new & df[key].isin((set(names) | set(shared)) & written) & ~has_result
    for name, old in df[earlier].groupby(key, sort=False):
        rows = df.index[new & (df[key] == name)]
        known = old.ffill().iloc[-1]
        for col in df.columns:
            if col in ORIENTATION_COLUMNS or col == "_file" or pd.isna(known[col]):
                continue
            if df.loc[rows, col].isna().all():
                df.loc[rows, col] = known[col]
    differ = []
    for name in sorted(set(shared) & written):
        before = {tuple(r) for r in df[earlier & (df[key] == name)].drop(columns="_file").astype(object)
                  .where(lambda x: x.notna(), None).itertuples(index=False)}
        after = {tuple(r) for r in df[new & (df[key] == name)].drop(columns="_file").astype(object)
                 .where(lambda x: x.notna(), None).itertuples(index=False)}
        if before and not after <= before:
            differ.append(name)
    if differ and warnings is not None:
        warnings.append(f"{table}: {len(differ)} name(s) also given by other files keep their earlier rows alongside the "
                        f"new rows, which differ: {', '.join(differ[:5])}{' …' if len(differ) > 5 else ''}")
    dropped = earlier & df[key].isin(set(names))
    return df[~dropped].drop(columns="_file").reset_index(drop=True)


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
#: files that are no instrument's output: not opened
_NOT_LAB_FILES = (".pdf", ".png", ".jpg", ".jpeg", ".tif", ".tiff", ".gif", ".svg", ".zip", ".gz", ".7z", ".rar", ".xls",
                  ".xlsx", ".ods", ".doc", ".docx", ".rtf", ".ppt", ".pptx", ".html", ".md", ".json", ".py", ".ipynb")
_HUJI_ROW = re.compile(r"\S+\t\S+\t\d{1,2}/\d{1,2}/\d{2,4}\t\d{1,2}:\d{2}\t[A-Z]+\t")
_LIVDB_PROTOCOL = re.compile(r"((TH|MW)-PI-|IZZI)")


def _numbers(words: Sequence[str]) -> Optional[List[float]]:
    """The words as numbers, or None when one is not."""
    try:
        return [float(w) for w in words]
    except ValueError:
        return None


def _named_numbers(lines: Sequence[str]) -> Tuple[List[str], List[List[float]]]:
    """(names, numbers) of lines that each give a name and then numbers; empty when a line does not."""
    rows = [line.split() for line in lines]
    numbers = [_numbers(row[1:]) for row in rows]
    if not rows or any(not n for n in numbers):
        return [], []
    return [row[0] for row in rows], numbers


def _looks_like_tensor(values: Sequence[float]) -> bool:
    """Six elements of a tensor normalized to a trace of 1, the diagonal ones first."""
    return (len(values) == 6 and abs(sum(values[:3]) - 1) < 0.01 and min(values[:3]) > 0
            and max(abs(v) for v in values[3:]) < 0.2)


def _recognise_columns(lines: Sequence[str]) -> str:
    """A format key for files that are only columns of names and numbers; '' where they could be something else.

    Each is recognised by what its numbers must be, not by how many there are: a tensor has a trace of 1, a
    MINI line's declination, inclination and intensity are those of its x, y and z. Two columns of numbers
    (a Curie balance file, but as well a hysteresis loop or a depth profile) are left unrecognised.
    """
    first = [line.split() for line in lines[:4]]
    if (len(first) == 4 and len(first[0]) in (1, 5) and (len(first[0]) == 1 or _numbers(first[0][1:]))
            and all(len(row) == 5 and _numbers(row) for row in first[1:])):
        return "k15"
    tensors = [_numbers(line.split()) for line in lines]
    if all(t and len(t) in (6, 7) and _looks_like_tensor(t[:6]) for t in tensors):       # a 7th column is sigma
        return "s_magic"
    if all(len(line.split()) >= 14 and _looks_like_tensor(_numbers(line.split()[1:7]) or ()) for line in lines):
        return "kly4s"
    mini = [[w.strip() for w in line.rstrip(" ,").split(",")] for line in lines]
    values = [_numbers(row[1:]) if len(row) == 7 else None for row in mini]
    if all(values):
        from pmagpy import pmag
        if all(abs(pmag.dir2cart([v[0], v[1], v[2]]) - v[3:6]).max() <= 0.01 * abs(v[2]) + 0.002 for v in values):
            return "mini"
    names, numbers = _named_numbers(lines)
    if not names:
        return ""
    repeated = len(set(names)) < len(names)
    if all(len(n) in (6, 7) and _looks_like_tensor(n[:6]) for n in numbers):
        return "s_magic"
    if (repeated and all(len(n) >= 5 for n in numbers)
            and all(n[0] >= 0 and 0 <= n[1] <= 180 and 0 < n[2] < 100 and 0 <= n[3] <= 360 and abs(n[4]) <= 90 for n in numbers)):
        return "sio"                                                   # treatment, csd, moment (emu), dec, inc
    if (not repeated and len(names) > 2 and all(len(n) == 4 for n in numbers)
            and all(0 <= n[0] <= 360 and abs(n[1]) <= 90 and 0 <= n[2] <= 360 and 0 <= n[3] <= 180 for n in numbers)
            and len({(n[2], n[3]) for n in numbers}) < len(numbers)):
        return "azdip"                                                 # samples of a site share their bedding
    return ""


def _recognise_iodp(lines: Sequence[str]) -> str:
    """Which IODP report (LIMS or LORE, .csv) a file is, by its column headings; '' if none.

    A cryogenic magnetometer report of LORE gives the step in Treatment Type and Treatment Value and the
    background & drift corrected direction; the Janus and older LIMS exports give it in Demag level (mT),
    with the background & tray corrected direction, and one converter reads their sections and cubes. The
    section and the discrete report of LORE have the same headings: what was measured is in the Text ID,
    which begins with SHLF (a section half) or SECT in the first.
    """
    rows = list(csv.reader(lines))
    header = [convert.iodp_header_label(h.strip()).lower() for h in rows[0]]
    if not {"exp", "site", "hole", "text id"} <= set(header):
        return ""
    if "date sample logged" in header:
        return "iodp_samples"
    if "kmax susceptibility (si)" in header:
        return "iodp_kly4s"
    if "raw data .jr6 file" in header:
        return "iodp_jr6"
    if "demag level (mt)" in header:
        return "iodp_srm_lims"
    if {"inclination raw (deg)", "treatment value", "intensity background & drift corrected (a/m)"} <= set(header):
        at = header.index("text id")
        ids = [row[at] for row in rows[1:] if len(row) > at and row[at]]
        if ids:
            return "iodp_srm" if ids[0].startswith(("SHLF", "SECT")) else "iodp_dscr"
    return ""


def recognise_file(path: str) -> str:
    """The format of one file, from its content: a key of :data:`FORMATS`, ``"magic"`` for a MagIC
    contribution file, or '' when it is none of them or could be more than one.

    Reads the beginning of the file. Nothing is assumed from the extension ``.dat``, which many formats share.
    """
    name = os.path.basename(path).lower()
    if name.endswith(_NOT_LAB_FILES):
        return ""
    try:
        with open(path, "rb") as fh:
            data = fh.read(8192)
            more = bool(fh.read(1))
    except OSError:
        return ""
    if convert._2G_BIN_HEADER.search(data[:512].decode("latin-1")):
        return "2g_bin"
    if b"\x00" in data:
        return ""
    text = data.decode("utf-8-sig", errors="replace").replace("\r\n", "\n").replace("\r", "\n")
    if more:                                                           # the last line may be cut short
        text = text[:text.rfind("\n") + 1] or text
    if text.startswith("tab"):
        if _looks_like_orient(text):
            return "orient"
        from pmagpy_app_magic_tools.magic_upload import is_upload_file
        return "magic" if is_upload_file(path) else ""
    lines = [line for line in text.split("\n") if line.strip()]
    if not lines:
        return ""
    first = lines[0]
    if "Parameters sample & data" in text:
        return "rennes"
    if re.match(r"Id:\S+\s+in:", first) and "az:" in first:
        return "starmac"
    if first.startswith("SQUID;") and "\n#;" in text or first.startswith("SQUID") and "Bstr" in text and "Xkomp" in text:
        return "ikayaki"
    if first.lower().startswith("name:") and "weight:" in first.lower():
        return "vftb"
    if first.upper().startswith("AUTOCORE") and "Lcl Dcl" in text:
        return "bgc"
    if "SPEC.ANGLES" in text and "TECT.ANGLES" in text:
        return "jr6_txt"
    if "ANISOTROPY OF SUSCEPTIBILITY" in text and re.search(r"Program\s+(SUFAR|SAFYR|SUSAR)", text, re.IGNORECASE):
        return "sufar4"
    if any(line.startswith("NAME\t") for line in lines[:6]) and "DEMAG" in text:
        return "2g_asc"
    header = [h.strip().strip('"').lower() for h in first.split("\t")]
    if {"specimen", "treatment", "treatment_type", "moment"} <= set(header):
        return "generic"
    if "sample id" in header and "declination: unrotated" in header:
        return "2g_tab"
    if len(lines) > 2 and lines[1].lstrip().startswith("LAT:") and "TREAT" in lines[2]:
        return "ldeo"
    if all(_HUJI_ROW.match(line) for line in lines[:3]):
        return "huji"
    fields = [f.strip() for f in first.split(",")]
    if len(fields) > 13 and _numbers(fields[1:10]) and _LIVDB_PROTOCOL.match(fields[10]):
        return "livdb"
    if name.endswith((".af", ".th", ".tt", ".dat")) and len(lines) > 2 and lines[1].count(",") == 6 and lines[2].count(",") == 6:
        return "utrecht"
    if name.endswith(".csv"):
        return _recognise_iodp(lines)
    if name.endswith(".dat"):
        legacy = convert.legacy_lab_format(text, os.path.basename(path))
        if legacy:
            return legacy
    return _recognise_columns(lines)


def guess_format(names: Sequence[str], directory: str = "") -> Tuple[str, Dict[str, str]]:
    """A format key for the files of a directory, and a role per file.

    From the content of the files (:func:`recognise_file`), when ``directory`` says where they are, and from
    the extensions that belong to one format. Returns ``("", {})`` when nothing is recognised.
    """
    key, roles, _ = recognise_files(names, directory)
    return key, roles


def recognise_files(names: Sequence[str], directory: str = "") -> Tuple[str, Dict[str, str], bool]:
    """As :func:`guess_format`, and whether the guess is certain.

    It is certain when every file recognised was recognised from its content or from an extension only one
    format uses, and they are all of one format (or of the one that has to be converted first, an orientation
    file before the lab files). A guess from an extension several formats use, or a folder whose files are of
    two lab formats, is not. PMD files beside .rs3 files of the same names (Remasoft's exports of them) leave
    the .rs3 files the format.
    """
    roles: Dict[str, str] = {}
    lower = {n: n.lower() for n in names}
    sams = [n for n in names if lower[n].endswith(".sam")]
    if sams:
        stems = [os.path.splitext(n)[0].rstrip("-") for n in sams]
        for n in names:
            if n in sams:
                roles[n] = "CIT index"
            elif lower[n].endswith(".lsq"):
                roles[n] = "CIT fits (PaleoMag .LSQ)"
            elif any(n.startswith(s) for s in stems):
                roles[n] = "CIT specimen"
        # the extension says CIT; the contents say it without doubt only when every .sam reads as an index
        certain = not directory or not any(sam_problem(os.path.join(directory, n)) for n in sams)
        return "cit", roles, certain
    recognised: Dict[str, List[str]] = {}    # format key -> its files
    from_usual_extension = False
    for n in names:
        key = next((k for k in _OWN_EXTENSION if lower[n].endswith(FORMATS[k].extensions)), "")
        if not key and directory:
            key = recognise_file(os.path.join(directory, n))
        if not key:
            key = next((k for k, extensions in _USUAL_EXTENSION.items() if lower[n].endswith(extensions)), "")
            from_usual_extension = from_usual_extension or bool(key)
        if key == "magic":                   # a downloaded contribution is a .txt like any other
            return "magic", {n: "MagIC contribution file"}, True
        if key:
            recognised.setdefault(key, []).append(n)
    if not recognised:
        return "", {}, False
    # PMD files exported by Remasoft beside the .rs3 files they came from: the .rs3 files are the ones to convert
    if "rs3" in recognised and "pmd" in recognised:
        stems = {os.path.splitext(n)[0].lower() for n in recognised["rs3"]}
        if all(os.path.splitext(n)[0].lower() in stems for n in recognised["pmd"]):
            del recognised["pmd"]
    # what has to be converted first goes before the format most of the files are in
    first = next((k for k in ("rennes", "orient", "iodp_samples") if k in recognised), "")
    key = first or max(recognised, key=lambda k: len(recognised[k]))
    certain = not from_usual_extension and (len(recognised) == 1 or bool(first))
    return key, {n: "Orientation file" if key == "orient" else FORMATS[key].label for n in recognised[key]}, certain


#: formats whose extensions no other format uses
_OWN_EXTENSION = ("col", "rs3", "jr6_jr6", "pmd", "tdt")
#: what an extension usually means, for a file whose content says nothing (or is not at hand)
_USUAL_EXTENSION = {"livdb": (".livdb", ".livdb.csv"), "agm": (".agm", ".irm", ".hys", ".dcd"), "utrecht": (".af", ".th")}


# ----- the formats -----------------------------------------------------------------------------

FORMATS: Dict[str, Format] = {}


def _add(fmt: Format) -> Format:
    FORMATS[fmt.key] = fmt
    return fmt

EXAMPLES = "data_files/convert_2_magic"      # example paths below are relative to the PmagPy checkout

PROTOCOLS = (("AF", "AF demagnetization"), ("T", "thermal (including Thellier)"), ("N", "NRM only"),
             ("TRM", "TRM acquisition"), ("ANI", "anisotropy"), ("S", "Shaw"), ("I", "IRM acquisition"),
             ("D", "double AF (DC bias)"), ("G", "triple AF (GRM)"), ("CR", "cooling rate"))
CODELIST = Field("codelist", "codes", "Lab protocols", "All the protocols in the file. The treatment steps are interpreted with these.",
                 choices=PROTOCOLS)
EXPERIMENT = Field("experiment", "choice", "Experiment", "The experiment the treatment steps in the file belong to.",
                   required=True,                  # no default on purpose: the file cannot say, so the analyst must
                   choices=(("Demag", "AF and/or thermal demagnetization"), ("PI", "thermal paleointensity (ZI/IZ/IZZI)"),
                            ("ATRM 6", "anisotropy of TRM, 6 positions"), ("AARM 6", "anisotropy of ARM, 6 positions"),
                            ("CR", "cooling rate")))
#: pmag.orient's conventions: how a field azimuth and dip give the azimuth and dip of the lab arrow (hade: angle from vertical)
ORIENTATION_CONVENTIONS = (("1", "1 · Pomeroy: azimuth; dip = −hade"), ("2", "2 · strike; dip = −hade"),
                           ("3", "3 · azimuth; dip = 90 − hade"), ("4", "4 · azimuth and dip as written"),
                           ("5", "5 · AzDip: azimuth; dip = plunge − 90"), ("6", "6 · azimuth − 90; dip = 90 − hade"))
#: what the conventions' short labels stand for, for the help of a field that offers them
ORIENTATION_CONVENTIONS_HELP = (
    " The lab arrow's azimuth and dip from the azimuth and dip in the file: 1, the azimuth and hade (angle from "
    "vertical) of the drill direction (Pomeroy); 2, the strike of the plane normal to the drill direction and the "
    "hade; 3, the azimuth and hade of the drill direction with the lab arrow along it; 4, the lab arrow as written "
    "(unoriented samples too); 5, the azimuth and plunge of the drill direction (AzDip); 6, the azimuth − 90 and "
    "the hade.")
OR_CON = Field("or_con", "choice", "Orientation convention", "How the azimuth and dip in the file give the "
               "orientation of the lab arrow." + ORIENTATION_CONVENTIONS_HELP, default="3",
               choices=ORIENTATION_CONVENTIONS)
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
ORIENTATION_METHODS = Field("meth_code", "codes", "Orientation method codes", "How the samples were oriented "
                            "(written as SO-NO when none is given).", choices=ORIENTATION_CODES)
ORIENTATION_CHECK = Field("tolerance", "float", "Orientation check (°)", "Largest angle allowed between the "
                          "geographic directions in the file and those calculated from the converted orientation. "
                          "A file that differs by more is not converted.", default=0.5)
#: 2G replicates: kept, averaged or the last kept (noave and savelast of the converters, as one choice)
REPLICATES_2G = Field("noave", "choice", "Replicate measurements", NOAVE.help + " Keeping only the last suits a "
                      "step that was measured again because the first measurement was rejected.", default="keep",
                      choices=(("keep", "Keep replicate measurements"), ("average", "Average replicate measurements"),
                               ("last", "Keep only the last replicate")))


def _replicates_2g(values: dict) -> dict:
    """``noave`` and ``savelast`` of the 2G converters from the one choice (True and False as for other formats)."""
    choice = values.get("noave")
    choice = "keep" if _blank(choice) or choice is True else "average" if choice is False else choice
    return {"noave": choice != "average", "savelast": choice == "last"}


#: lab protocols the SIO and LDEO files cannot hold together: the steps of a file are read as one or the other
AF_OR_T = "AF and thermal steps are written the same way in these files, so one conversion reads them as one or the other"


def _af_or_t(values: dict) -> str:
    """Why AF and T together are refused (the steps would all be read as thermal), or ''."""
    codes = values.get("codelist") or ()
    codes = codes.split(":") if isinstance(codes, str) else list(codes)
    if "AF" in codes and "T" in codes:
        return (f"“Lab protocols” has both AF demagnetization and thermal. {AF_OR_T}: convert the AF files and "
                "the thermal files separately, the second with “Add to existing tables”.")
    return ""


def _s_layout(paths: Sequence[str]) -> Tuple[Dict[str, object], str]:
    """Whether the lines of .s files start with a name and end with a sigma, from their first line."""
    lines = []
    for path in paths:
        try:
            with open(path, encoding="utf-8", errors="replace") as fh:
                lines.append(next((line.split() for line in fh if line.strip()), []))
        except OSError:
            continue
    if not lines or not all(lines):
        return {}, ""
    named = [_numbers(words[:1]) is None for words in lines]
    if len(set(named)) != 1:
        return {}, ""
    counts = {len(words) - named[0] for words in lines}
    if len(counts) != 1 or counts & {6, 7} != counts:
        return {}, ""
    settings = {"name_in_file": named[0], "sigma": counts == {7}}
    said = ["a specimen name" if named[0] else "no specimen name", "six elements",
            "and a sigma" if counts == {7} else "and no sigma"]
    return settings, f"Read from the files: each line has {said[0]}, {said[1]} {said[2]}."


def _huji_orientations(paths: Sequence[str]) -> Tuple[Dict[str, object], str]:
    """The HUJI file of sample orientations beside the data files (first line Sample ID, Alpha …), if there is one."""
    folders = {os.path.dirname(p) for p in paths}
    if len(folders) != 1:
        return {}, ""
    folder = folders.pop()
    found = []
    for name in sorted(os.listdir(folder or ".")):
        path = os.path.join(folder, name)
        if path in paths or not os.path.isfile(path) or name.lower().endswith(_NOT_LAB_FILES):
            continue
        try:
            with open(path, encoding="utf-8", errors="replace") as fh:
                first = fh.readline().lower()
        except OSError:
            continue
        if first.startswith("sample id") and "alpha" in first:
            found.append(name)
    if len(found) != 1:
        return {}, ""
    return {"datafile": found[0]}, f"Orientation file found beside the data: {found[0]}."


def _agm_curves(paths: Sequence[str]) -> Tuple[Dict[str, object], str]:
    """Whether 2900 ASCII files (old MicroMag) are backfield curves: their data lines have a third, remanence,
    column. A current MicroMag file names its curve itself."""
    backfield, loops = [], []
    for path in paths:
        try:
            with open(path, encoding="utf-8", errors="replace") as fh:
                lines = [fh.readline() for _ in range(3)]
        except OSError:
            continue
        if not lines[0].startswith('"Model 2900 ASCII Data File'):
            continue
        (backfield if len(lines[2].split(",")) == 3 else loops).append(os.path.basename(path))
    if backfield and not loops:
        return {"bak": True}, "Read from the files: backfield curves (a remanence column)."
    if backfield and loops:
        return {}, (f"{', '.join(backfield[:3])}{' …' if len(backfield) > 3 else ''} "
                    f"{'is a backfield curve' if len(backfield) == 1 else 'are backfield curves'}: convert "
                    f"{'it' if len(backfield) == 1 else 'them'} separately, with “Backfield (IRM) curve”.")
    return ({"bak": False}, "") if loops else ({}, "")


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
SAMPLE_NC_HOW = Field("sample_nc_how", "choice", "Sample name is", "How the sample name is derived from the specimen name.",
                      default="same", choices=NC_HOW)
SAMPLE_NC_N = Field("sample_nc_n", "text", "… N or delimiter", "The number of characters to keep or remove, or the delimiter.", default="0",
                    when=("sample_nc_how", ("initial", "terminal", "delimiter")))
SITE_NC_HOW = Field("site_nc_how", "choice", "Site name is", "How the site name is derived from the sample name.",
                    default="same", choices=NC_HOW)
SITE_NC_N = Field("site_nc_n", "text", "… N or delimiter", "The number of characters to keep or remove, or the delimiter.", default="0",
                  when=("site_nc_how", ("initial", "terminal", "delimiter")))


#: the lab field of the in-field steps: asked for the protocols that have them
IN_FIELD = ("T", "TRM", "ANI", "CR")
#: the protocols whose lab field has one direction (anisotropy positions give their own)
ONE_DIRECTION = ("T", "TRM", "CR")
SIO_PROTOCOLS = PROTOCOLS


def _sio_file(path: str, values: dict, kwargs: dict) -> dict:
    """For one SIO file: AF with a thermal protocol only when every line gives the unit of its step (C or mT,
    the newest SIO format); otherwise every step would be read as thermal and the file is not converted."""
    codes = str(kwargs.get("codelist", "")).split(":")
    thermal = [c for c in ("T", "TRM", "CR") if c in codes]
    if "AF" in codes and thermal:
        lines = _file_lines(path)
        units = convert._sio_step_units(lines)
        if not (units and all(units)):
            raise NotConverted(f"“Lab protocols” has both AF demagnetization and thermal, and the lines of this file "
                               f"do not give the unit of their steps (C or mT), so every step would be read as "
                               f"thermal: convert the AF files and the thermal files separately, the second with "
                               f"“Add to existing tables”.")
    return kwargs


def _file_lines(path: str) -> List[str]:
    """The lines of a text file, as the converters read them."""
    with open(path, encoding="utf-8", errors="replace") as fh:
        return fh.read().replace("\r\n", "\n").replace("\r", "\n").split("\n")

_add(Format(
    "sio", "SIO", convert.sio,
    fields=(Field("codelist", "codes", "Lab protocols", "Required, as the file does not say how its steps were "
                  "made. Choose every protocol in the file. AF with thermal is read only from files whose lines "
                  "give the unit of each step (C or mT); otherwise convert AF and thermal files separately.",
                  required=True, choices=SIO_PROTOCOLS),
            *DEMAG_BLOCK,
            replace(LABFIELD, help="DC field of the in-field steps (Thellier, TRM, anisotropy, cooling rate; the "
                    "total TRM of a Shaw experiment).", when=("codelist", IN_FIELD + ("S",))),
            replace(PHI, when=("codelist", ONE_DIRECTION + ("S",))),
            replace(THETA, when=("codelist", ONE_DIRECTION + ("S",))),
            replace(PEAKFIELD, help="Peak AF field of the ARM steps (AF anisotropy, Shaw).",
                    when=("codelist", ("ANI", "S"))),
            Field("arm_labfield", "float", "ARM DC field (μT)", "DC field of the ARM steps of the Shaw experiment.",
                  required=True, when=("codelist", ("S",))),
            Field("trm_peakT", "float", "TRM temperature (°C)", "Temperature of the total TRM step of the Shaw "
                  "experiment.", required=True, when=("codelist", ("S",))),
            Field("coil", "choice", "IRM coil", "ASC coil used when IRM fields are in volts.",
                  choices=(("", "fields in mT"), ("1", "coil 1"), ("2", "coil 2"), ("3", "coil 3")),
                  when=("codelist", ("I",))),
            Field("cooling_rates", "text", "Cooling rates", "Comma-separated cooling rates (K/min) in the order of "
                  "the steps XXX.10, XXX.20 …", required=True, when=("codelist", ("CR",))),
            INSTRUMENT, TIMEZONE),
    prepare_file=_sio_file,
    extensions=(".dat", ".txt", ".mag"),
    examples=(("sio_magic/sio_af_example.dat", {"codelist": ["AF"], "location": "Hawaii", "specnum": 1}),
              ("sio_magic/sio_thermal_example.dat", {"codelist": ["T"], "specnum": 1, "labfield": 25})),
    notes="Scripps format: one line per measurement, tab or space delimited. Older files do not say whether their "
          "steps are AF or thermal: convert the AF files and the thermal files separately, each with its protocol, "
          "the second with “Add to existing tables”. Files whose lines end with the date, the unit of the step (C "
          "or mT) and the field (the newest format) can hold both. Shaw steps are coded XXX.0Y: 0.00 the NRM, "
          "0.01 and 0.03 the ARMs, 0.02 the total TRM, XXX.0Y their AF demagnetization at XXX mT."))

_add(Format(
    "cit", "CIT", convert.cit,
    fields=(Field("location", "text", "Location name", "The MagIC location these sites belong to.", default="unknown"),
            Field("sitename", "text", "Site name", "Puts every specimen in the file in this site. Leave blank to read the site from the names."),
            Field("samp_con", "naming", "Sample naming convention", "How the site name is read from the sample name.",
                  default="3"),
            SPECNUM,
            # CIT steps are already averaged over the measurement orientations, so a repeated step
            # is a remeasurement worth keeping; Pmag GUI's CIT dialog also keeps them
            Field("noave", "bool", "Replicate measurements", NOAVE.help, default=True, choices=REPLICATES),
            USER,
            Field("methods", "codes", "Orientation method codes",
                  "How the samples were oriented. SO-CMD-NORTH (the declination correction in the .sam header) is "
                  "always added. Specimens whose file has \"sun compass\" on the first line get SO-SUN instead "
                  "of SO-MAG.", default="",
                  choices=ORIENTATION_CODES),
            Field("meas_n_orient", "int", "Orientations per measurement", "Number of positions the specimen was measured in.",
                  default=8),
            Field("norm", "choice", "Normalization", "Units of the volume or mass in the specimen files "
                  "(exactly 1.0 means not normalized).", default="cc",
                  choices=(("cc", "cm³"), ("m3", "m³"), ("g", "g"), ("kg", "kg"))),
            Field("lsq_file", "bool", "Import the PaleoMag fits", "Reads the fits of the .LSQ file beside the .sam file "
                  "(the same name, or the only .LSQ file in the folder) into the specimens table.", default=True),
            Field("oersted", "bool", "AF steps in", "The unit of the alternating field steps in the specimen files.",
                  default=True, choices=((True, "gauss (oersted), as the CIT format defines"), (False, "mT"))),
            replace(LABFIELD, help="DC field of the in-field steps (TTI, TTP, IRM and the IZZI step codes); 0 for none."),
            PHI, THETA, INSTRUMENT),
    kwargs={"mag_file": "magfile", "location": "locname"},
    prepare_file=_cit_file,
    extensions=(".sam",),
    examples=(("cit_magic/PI47/PI47-.sam", {"location": "Slate Islands", "samp_con": "2", "specnum": 1}),
              ("cit_magic/MIT/7325B/7325B.sam", {"samp_con": "1"}),
              ("cit_magic/USGS/bl9-1/bl9-1.sam", {"samp_con": "1"})),
    notes="Choose the .sam index file; the specimen files it lists need to be in the same folder. Site latitude "
          "and longitude are read from the .sam header (at the precision given there). The fits PaleoMag saved in "
          "the .LSQ file of the same name are imported with the measurements."))

_add(Format(
    "2g_bin", "2G binary", convert._2g_bin,
    fields=(EXPERIMENT, LOCATION, replace(SAMP_CON, default="2"), SPECNUM, LAT, LON, REPLICATES_2G, USER,
            replace(OR_CON, default="5", help=OR_CON.help + " The 2G software stores the plunge of the core axis + 90 "
                    "(convention 5)."),
            GMETHS,
            replace(LABFIELD, help="DC field of the in-field steps.", default=None, required=True,
                    when=("experiment", ("PI", "ATRM 6", "AARM 6", "CR"))),
            replace(PHI, when=("experiment", ("PI", "CR"))), replace(THETA, when=("experiment", ("PI", "CR"))),
            Field("cooling_times_list", "text", "Cooling rates", "Comma-separated cooling rates (K/min) in the order "
                  "of the steps XXX.1, XXX.2 … (XXX.10, XXX.20 …); the last is that of the alteration check XXX.7.",
                  required=True, when=("experiment", ("CR",))),
            INSTRUMENT,
            Field("dec_corr", "bool", "Declination correction", "The declination correction stored in the file is added "
                  "to the azimuths and bedding dip directions. The geographic directions in the file include it.", default=True,
                  choices=((True, "add the file's correction"), (False, "leave it out"))),
            Field("specname", "bool", "Specimen name from file name", "Rather than from inside the file, where the 2G "
                  "software keeps 8 characters.", default=False)),
    kwargs={"phi": "labfield_phi", "theta": "labfield_theta", "instrument": "inst"},
    prepare=_replicates_2g,
    input_dir_kw="input_dir",
    extensions=(".dat",),
    examples=(("2g_bin_magic/mn1/mn001-1a.dat", {}),),
    notes="One binary file per specimen; choose all of them. The geographic directions stored in the files are used "
          "to check the orientation convention. If the converter warns that they do not match it, try another "
          "convention."))

_add(Format(
    "2g_asc", "2G ASCII", convert._2g_asc,
    fields=(LOCATION, replace(SAMP_CON, default="2"), SPECNUM, LAT, LON, REPLICATES_2G, USER,
            replace(OR_CON, default="5", help=OR_CON.help + " The 2G software stores the plunge of the core axis + 90 "
                    "(convention 5)."),
            GMETHS, INSTRUMENT),
    kwargs={"instrument": "inst"},
    prepare=_replicates_2g,
    input_dir_kw="input_dir",
    extensions=(".asc",),
    examples=(("2g_asc_magic/_2g_asc/DR3B.asc", {}), ("2g_asc_magic/_2g_asc/OK3_15af.asc", {})),
    notes="ASCII exports of the 2G software, one specimen per file; choose all of them. AF and thermal "
          "demagnetization only (the converter reads no in-field steps)."))

_add(Format(
    "2g_tab", "2G tab-delimited export (.dat)", convert._2g_tab,
    fields=(LOCATION, replace(SAMP_CON, default="2"), SPECNUM, LAT, LON,
            NOAVE, USER, INSTRUMENT,
            Field("volume", "float", "Specimen volume (cm³)", "Used only for files without a Volume column."),
            ORIENTATION_METHODS,
            Field("untreated", "choice", "Rows without a step", "Rows that have a direction but no temperature or field.",
                  default="skip", choices=(("skip", "leave them out"), ("next", "take the step of the next row"))),
            replace(ORIENTATION_CHECK, help="Largest angle allowed between a direction in the file and the one "
                    "calculated from its X/Y/Z components, or from the converted orientation and bedding, before a "
                    "warning is given.")),
    together=True,
    extensions=(".dat", ".txt"),
    examples=(("2g_tab_magic/han2022/SYTJG5-205.DAT", {}),),
    notes="Text files from the 2G software with a header row of column names (Sample ID, Declination: Unrotated …). "
          "Choose all of them. They are converted together, so a specimen measured in two files becomes one specimen."))

_add(Format(
    "generic", "Generic (PmagPy)", convert.generic,
    fields=(EXPERIMENT, LOCATION, SAMPLE_NC_HOW, SAMPLE_NC_N, SITE_NC_HOW, SITE_NC_N, LAT, LON, NOAVE, USER,
            replace(LABFIELD, help="DC field of the in-field steps.", default=None, required=True,
                    when=("experiment", ("PI", "ATRM 6", "AARM 6", "CR"))),
            replace(PHI, when=("experiment", ("PI", "CR"))), replace(THETA, when=("experiment", ("PI", "CR"))),
            Field("cooling_times_list", "text", "Cooling rates", "Comma-separated cooling rates (K/min) in the order "
                  "of the steps XXX.10, XXX.20 …", required=True, when=("experiment", ("CR",)))),
    kwargs={"mag_file": "magfile", "phi": "labfield_phi", "theta": "labfield_theta"},
    prepare=_generic_naming,
    extensions=(".txt", ".dat", ".csv"),
    examples=(("generic_magic/generic_magic_example.txt", {"experiment": "Demag"}),),
    notes="PmagPy's tab-delimited format. See the generic_magic help for the columns."))

_add(Format(
    "huji", "HUJI", convert.huji,
    fields=(Field("codelist", "codes", "Lab protocols", "Required: every protocol in the file. Alternating-field "
                  "files are converted with AF alone.", required=True,
                  choices=tuple(c for c in PROTOCOLS if c[0] in ("AF", "T", "N", "TRM", "ANI", "CR"))),
            LOCATION, SAMP_CON, SPECNUM, NOAVE, USER,
            replace(LABFIELD, help="DC field of the in-field steps (Thellier, TRM, anisotropy, cooling rate).",
                    when=("codelist", IN_FIELD)),
            replace(PHI, when=("codelist", ONE_DIRECTION)), replace(THETA, when=("codelist", ONE_DIRECTION)),
            Field("datafile", "text", "Orientation file", "Optional: the name of the file of sample orientations "
                  "(Sample ID, Alpha (azi), Betha (dip) …) in the same folder as the data file."),
            Field("CR_cooling_times", "text", "Cooling rates", "Comma-separated cooling rates (K/min) in the order of "
                  "the steps XXX.10, XXX.20 …", when=("codelist", ("CR",)))),
    kwargs={"mag_file": "magfile"},
    suggest=_huji_orientations,
    extensions=(".txt", ".dat"),
    examples=(("huji_magic/Massada_AF_HUJI_new_format.txt", {"codelist": ["AF"]}),),
    notes="Hebrew University format. A file of sample orientations (Sample ID, Alpha (azi), Betha (dip) …) can go "
          "with the data file: leave it out of the files to convert and give its name under “Orientation file”."))

_add(Format(
    "ldeo", "LDEO", convert.ldeo,
    fields=(Field("codelist", "codes", "Lab protocols", "Required, as the file does not say how its steps were "
                  f"made. Choose every protocol in the file. {AF_OR_T}: convert AF and thermal files separately.",
                  required=True, choices=tuple(c for c in PROTOCOLS if c[0] in ("AF", "T", "N", "TRM", "ANI"))),
            LOCATION, SAMP_CON, SPECNUM, NOAVE,
            replace(LABFIELD, help="DC field of the in-field thermal steps (Thellier, TRM, ATRM).",
                    when=("codelist", ("T", "TRM", "ANI"))),
            replace(PHI, when=("codelist", ("T", "TRM"))), replace(THETA, when=("codelist", ("T", "TRM"))),
            Field("mass_or_vol", "choice", "Normalized by", "What the normalization column in the file contains.", default="v",
                  choices=(("v", "volume"), ("m", "mass"))),
            Field("intensity_units", "choice", "Unit of J", "The format writes the total moment in 10⁻⁴ emu; files "
                  "exported from the IODP database (.ldgo) hold section-half magnetizations in A/m.",
                  default="1e-4 emu", choices=(("1e-4 emu", "moment, 10⁻⁴ emu (the format)"), ("emu", "moment, emu"),
                                               ("Am^2", "moment, A m²"), ("A/m", "magnetization, A/m"),
                                               ("emu/cc", "magnetization, emu/cm³")))),
    kwargs={"mag_file": "magfile"},
    check=_af_or_t,
    extensions=(".dat", ".txt", ".ldgo"),
    examples=(("ldeo_magic/ldeo_magic_example.dat", {"codelist": ["AF"]}),),
    notes="The orientation and bedding of each sample are found from the file's geographic (GDECL, GINCL) and "
          "tilt-corrected (BDECL, BINCL) directions; files whose geographic directions are the specimen "
          "directions (IODP cores) give none."))

#: steps written as another type and unit (thermal steps as AF steps in tens of degrees C, as in some
#: Remasoft and PMD files of the Rome laboratory); used by rs3 and pmd
STEP_TYPE = Field("step_type", "choice", "Steps are", "Every demagnetization step is read as this type, whatever "
                  "the file says.", default="",
                  choices=(("", "as written in the file"), ("T", "thermal, °C"), ("A", "alternating field, mT")))
STEP_SCALE = Field("step_scale", "float", "Multiply the step values by",
                   "10 for thermal steps written as AF steps in tens of °C (2mT for 20 °C, 64mT for 640 °C); a first "
                   "thermal step of 30 °C or less is then the NRM. Each step's description says what the file wrote.",
                   default=1)


def remasoft_export(path: str) -> bool:
    """Whether a PMD file was exported by AGICO's Remasoft: its first line is "JR6 file"."""
    try:
        with open(path, "rb") as fh:
            first = fh.readline(64)
    except OSError:
        return False
    return first.decode("latin-1").strip() == "JR6 file"


#: the Remasoft orientation parameters whose orientation can be recovered from a PMD export
REMASOFT_RECOVERABLE = "12 90 12 0"


def _rs3_beside(path: str) -> str:
    """The .rs3 file of the same name in the folder of ``path`` (any case of the extension); '' if none."""
    folder, stem = os.path.dirname(path), os.path.splitext(os.path.basename(path))[0]
    try:
        names = os.listdir(folder or ".")
    except OSError:
        return ""
    found = [n for n in names if n.lower() == f"{stem.lower()}.rs3"]
    return os.path.join(folder, found[0]) if found else ""


def _same_as_rs3(path: str, head: dict, tolerance: float = 0.5) -> bool:
    """Whether a PMD file exported by Remasoft with parameters 12 90 12 0 holds the orientation and bedding of
    the .rs3 header ``head``: a = SDec + 180, b = −SInc, s = BDec, d = BInc (an .rs3 file without them: True)."""
    rs3 = _numbers([head.get(k) or "" for k in ("SDec", "SInc", "BDec", "BInc")])
    if rs3 is None:
        return True
    try:
        with open(path, "rb") as fh:
            line = fh.read(4096).decode("latin-1").replace("\r\n", "\n").replace("\r", "\n").split("\n")[1]
        a, b, s, d = convert._pmd_header(line)[1]
    except (OSError, IndexError, ValueError):
        return True
    expected = ((rs3[0] + 180.) % 360., -rs3[1], rs3[2] % 360., rs3[3])
    return all(abs((x - y + 180.) % 360. - 180.) <= tolerance for x, y in zip((a % 360., b, s % 360., d), expected))


def _pmd_file(path: str, values: dict, kwargs: dict) -> dict:
    """The Remasoft orientation parameters for one PMD file, given only to a file exported by Remasoft.

    A Remasoft export holds the angles entered in Remasoft, not the PMD orientation, and the
    directions stored in it were calculated from them as if they were: converted as written, the
    geographic directions are wrong and the stored ones agree with them. The parameters P1–P4 are
    taken from the .rs3 file of the same name beside it, or from the form; without either the file
    is not converted. With the .rs3 file, an export whose P1–P4 are other than 12 90 12 0, whose
    bed is overturned (written by Remasoft as the upright bed), or whose orientation is not the
    one in the .rs3 file (exported before it was entered) is not converted either: the .rs3
    file holds what the export lost.
    """
    kwargs = {k: v for k, v in kwargs.items() if k != "agico_parameters"}
    if not remasoft_export(path):
        return kwargs
    name = os.path.basename(path)
    rs3 = _rs3_beside(path)
    if rs3:
        try:
            head = convert._rs3_read_file(rs3)[0]
        except (OSError, ValueError):
            head = {}
        parameters = " ".join(str(head.get(p, "")).strip() for p in ("P1", "P2", "P3", "P4")).split()
        if len(parameters) == 4:
            parameters = " ".join(parameters)
            if parameters != REMASOFT_RECOVERABLE:
                raise NotConverted(f"{name}: exported by Remasoft with orientation parameters {parameters} (from the "
                                   f".rs3 file of the same name), from which the PMD file's orientation cannot be "
                                   f"recovered. Convert the .rs3 files.")
            if (_numbers([head.get("BInc") or "0"]) or [0])[0] > 90:
                raise NotConverted(f"{name}: the .rs3 file of the same name gives an overturned bed, which the "
                                   f"Remasoft export writes as upright. Convert the .rs3 files.")
            if not _same_as_rs3(path, head):
                raise NotConverted(f"{name}: the orientation or bedding in this Remasoft export is not the one in "
                                   f"the .rs3 file of the same name (exported before the orientation was entered "
                                   f"or changed). Convert the .rs3 files.")
            print(f"-I- {name}: exported by Remasoft; orientation parameters {parameters} from "
                  f"{os.path.basename(rs3)}")
            return {**kwargs, "agico_parameters": parameters}
    given = str(values.get("agico_parameters") or "").strip()
    if not given:
        raise NotConverted(f"{name}: exported by Remasoft (first line \"JR6 file\"). Its orientation is given as the "
                           "angles entered in Remasoft, and the directions stored in it were calculated by treating "
                           "them as PMD angles, so neither is correct as written. Set “Remasoft orientation parameters” to the "
                           "project's P1–P4, or convert the .rs3 files.")
    return {**kwargs, "agico_parameters": given}


_add(Format(
    "pmd", "PMD (Enkin)", convert.pmd,
    fields=(LOCATION, SAMP_CON, SPECNUM, LAT, LON, NOAVE, ORIENTATION_METHODS,
            Field("dmg", "choice", "Demagnetization", "The type of the steps: read from each step label (A20, 20mT; "
                  "T350, 350C) unless set here. Steps labelled with a number alone need it: the file does not say "
                  "whether they are AF or thermal. When set, it applies to every step after the NRM.",
                  choices=(("", "read from the step labels"), ("af", "alternating field, mT"), ("t", "thermal, °C"))),
            Field("agico_parameters", "choice", "Remasoft orientation parameters",
                  "For PMD files exported by AGICO Remasoft (first line \"JR6 file\") without an .rs3 file of the "
                  "same name in the same folder: the project's P1–P4. Only 12 90 12 0 can be recovered; for "
                  "other parameters, convert the .rs3 files.",
                  choices=(("", "from the .rs3 file of the same name"), (REMASOFT_RECOVERABLE, REMASOFT_RECOVERABLE))),
            replace(STEP_SCALE, help="10 for thermal steps written as AF steps in tens of °C (2mT for 20 °C), with "
                                     "Demagnetization set to thermal; a first thermal step of 30 °C or less is then "
                                     "the NRM. Each step's description says what the file wrote.")),
    prepare_file=_pmd_file,
    extensions=(".pmd",),
    examples=(("pmd_magic/UCSC/PMD/ss0207a.pmd", {}), ("pmd_magic/IPGP/0110C.PMD", {"dmg": "af"}),
              ("pmd_magic/IPGP/0210C.pmd", {"dmg": "af"})),
    notes="One .pmd file per specimen; choose all of them. A PMD file exported by Remasoft (first line \"JR6 file\") "
          "is converted with the orientation parameters P1–P4 from the .rs3 file of the same name in the same "
          "folder, or with those set below. Without either, it is not converted."))

_add(Format(
    "jr6_jr6", "JR6 (.jr6)", convert.jr6_jr6,
    fields=(LOCATION, SAMP_CON, JR6_SPECNUM, LAT, LON, NOAVE,
            USER, replace(VOLUME, help="Used to convert the magnetization in the file (A/m) to moment."), JR6_STEPS,
            ORIENTATION_METHODS,
            Field("JR", "bool", "IODP JOIDES Resolution layout", "Files of IODP samples measured on the JOIDES "
                  "Resolution, with the components written as −z, y, x. Each sample is then a site, and "
                  "FS-C-DRILL-IODP:SP-SS-C:SO-V are added to the method codes. Not checked against a file: the .jr6 "
                  "files of IODP Expedition 402 have x, y, z and are read without it.", default=False)),
    kwargs={"unlabelled_steps": "step_type"},
    extensions=(".jr6",),
    examples=(("jr6_magic/AF.jr6", {}), ("jr6_magic/TRM.jr6", {}), ("jr6_magic/SML07.JR6", {})),
    notes="AGICO REMA6 data files (.jr6), fixed-width text; one file can hold many specimens. The orientation "
          "parameters P1–P4 on each line are converted to MagIC azimuth and dip."))

_add(Format(
    "rs3", "Remasoft (.rs3)", convert.rs3,
    fields=(LOCATION, SAMP_CON, SPECNUM, LAT, LON,
            # every row is kept: the limits of the stored fits count the file's rows
            Field("noave", "bool", "Replicate measurements", "Kept as separate rows, because the bounds of the "
                  "fits saved in Remasoft refer to them.", default=True, choices=REPLICATES),
            USER, INSTRUMENT, ORIENTATION_METHODS,
            Field("interpretations", "bool", "Import the saved fits",
                  "The lines and great circles saved in Remasoft are written to the specimens table.", default=True),
            Field("m_rows", "choice", "Steps with ID M", "Used when the heading of the step column gives no unit (Step[ ]).",
                  default="", choices=(("", "stop: the file does not give the unit"), ("T", "thermal, °C"),
                                       ("A", "alternating field, mT"))),
            Field("specname", "bool", "Specimen name from file name",
                  "Remasoft keeps only the first 8 characters of a name read from a 2G file.", default=False),
            ORIENTATION_CHECK, STEP_TYPE, STEP_SCALE,
            Field("af_offset", "float", "AF steps written as heating steps",
                  "For files that write each AF step as a thermal step of this offset plus the field in mT "
                  "(T 102 for 2 mT with 100). Leave blank otherwise.")),
    together=True,
    extensions=(".rs3",),
    examples=(("rs3_magic/PRG2-1C.rs3", {}), ("rs3_magic/BO6-6-3.rs3", {})),
    notes="AGICO Remasoft files, one specimen per file; choose all of them. They are converted together so that a "
          "specimen saved twice is detected. The orientation parameters P1–P4 are converted to MagIC azimuth and dip."))

_add(Format(
    "rennes", "Rennes (Geosciences Rennes)", convert.rennes,
    fields=(LOCATION, LAT, LON, USER, INSTRUMENT,
            Field("meth_code", "codes", "Orientation method codes", "How the samples were oriented (written as "
                  "SO-NO when none is given). The magnetic and sun compass azimuths in the file are written to each "
                  "sample's description.", choices=ORIENTATION_CODES),
            replace(ORIENTATION_CHECK, help="Largest angle allowed between the in situ directions in the file "
                    "and those calculated from the converted orientation. A file that differs by more is not "
                    "converted.")),
    together=True,
    extensions=(".txt", ".dat"),
    examples=(("rennes_magic/rennesFormat.txt", {}),),
    notes="Text files from the Geosciences Rennes laboratory, with a block for each specimen that gives the site, "
          "sample and specimen names, the AGICO orientation code and each step in specimen, in situ and "
          "tilt-corrected coordinates. The orientation is checked against the in situ directions in the file."))

DEMAG = Field("demag", "choice", "Demagnetization", "Required, as the file does not specify it.", required=True,
              choices=(("AF", "alternating field, steps in mT"), ("T", "thermal, steps in °C")))
LEGACY_VOLUME = Field("volume", "float", "Specimen volume (cm³)", "Used only when the file gives none.")
LEGACY_UNITS = (" Intensities are read as mA/m and bedding as dip direction, following Paleomagnetism.org. "
                "Neither is documented in the format.")

_add(Format(
    "ngu", "NGU (Norway)", convert.ngu,
    fields=(DEMAG, LOCATION, SAMP_CON, SPECNUM, LAT, LON, NOAVE, USER, INSTRUMENT, LEGACY_VOLUME, ORIENTATION_METHODS,
            ORIENTATION_CHECK),
    extensions=(".dat",),
    examples=(("ngu_magic/ngu.dat", {"demag": "T"}),),
    notes="Geological Survey of Norway format, one specimen per file. The geographic directions stored in the "
          "file are used to check the orientation." + LEGACY_UNITS))

_add(Format(
    "anglia", "East Anglia", convert.anglia,
    fields=(DEMAG, LOCATION, SAMP_CON, SPECNUM, LAT, LON, NOAVE, USER, INSTRUMENT, LEGACY_VOLUME, ORIENTATION_METHODS,
            ORIENTATION_CHECK),
    extensions=(".dat",),
    examples=(("anglia_magic/ANGLIA.dat", {"demag": "AF"}),),
    notes="University of East Anglia format, one specimen per file. The geographic directions stored in the "
          "file are used to check the orientation." + LEGACY_UNITS))

_add(Format(
    "munich", "Munich (older LMU)", convert.munich,
    fields=(DEMAG, LOCATION, SAMP_CON, SPECNUM, LAT, LON, NOAVE, USER, INSTRUMENT,
            Field("volume", "float", "Specimen volume (cm³)", "The file does not give a volume. If you enter one, moments are written as well."),
            ORIENTATION_METHODS,
            replace(ORIENTATION_CHECK, help="Largest angle allowed between the geographic and tilt-corrected "
                    "directions in the file and those calculated from the converted orientation and bedding. A file "
                    "that differs by more is not converted.")),
    extensions=(".dat",),
    examples=(("munich_magic/munich.dat", {"demag": "AF"}),),
    notes="Older LMU Munich format (LMU now writes PaleoMac .pmd). The geographic and tilt-corrected directions "
          "stored in the file are used to check the orientation." + LEGACY_UNITS))

_add(Format(
    "ikayaki", "Ikayaki / GTK (Helsinki)", convert.ikayaki,
    fields=(LOCATION, SAMP_CON, SPECNUM, LAT, LON, NOAVE, USER, INSTRUMENT,
            ORIENTATION_METHODS, ORIENTATION_CHECK),
    together=True,
    extensions=(".csv", ".dat"),
    examples=(("ikayaki_magic/helsinki.csv", {}), ("ikayaki_magic/helsinki-block.csv", {}),
              ("ikayaki_magic/GTK.dat", {})),
    notes="Helsinki (Ikayaki) CSV exports and GTK DAT files, one specimen per file; choose all of them. Core and "
          "hand samples are oriented following Ikayaki, and the orientation is checked against the geographic "
          "directions in each file."))

_add(Format(
    "starmac", "Starmac (Rennes, Thellier-Thellier)", convert.starmac,
    fields=(Field("labfield", "text", "Lab field (μT)", "The files do not hold it in a field of their own: a "
                  "number, or “com” to read it for each specimen from the number its comment starts with (com:45, "
                  "com:40_R).", required=True),
            Field("oriented", "bool", "Oriented specimens", "Write the sample orientation from the header (az:, "
                  "in:0). Unchecked: the samples are written without orientation (SO-NO).", default=True),
            Field("az_offset", "float", "Azimuth offset (°)", "Added to the header azimuth (az:) to give the "
                  "azimuth of the specimen x axis: −90 for the files of del Río et al. (2026). The convention may "
                  "depend on the laboratory, so there is no default.", required=True, when=("oriented", (True,))),
            replace(ORIENTATION_METHODS, when=("oriented", (True,))),
            Field("y_positions", "choice", "Y anisotropy positions", "The direction of the field in the Y+ and Y− "
                  "steps of the TRM anisotropy. A warning names the steps whose TRM points away from its label.",
                  default="labelled", choices=(("labelled", "as labelled: Y+ along +y"),
                                               ("reversed", "reversed: Y+ along −y (the Rennes files)"))),
            Field("m_is_mass", "bool", "m: is the mass (g)", "Write the m: field of each header as the specimen "
                  "weight.", default=True),
            Field("skip_unknown", "bool", "Leave out specimens with other steps", "A specimen with a step code "
                  "that is not one of the Thellier-Thellier experiment (e.g. the AF codes F0, F+, whose unit the "
                  "files do not give) is left out with a warning. Unchecked, it stops the conversion.",
                  default=False),
            LOCATION, SAMP_CON, SPECNUM, LAT, LON, TIMEZONE, USER),
    extensions=(".txt",),
    examples=(("starmac_magic/24QLL_Burgos.txt", {"labfield": "com", "az_offset": -90}),
              ("starmac_magic/24QLL_Rennes.txt", {"labfield": "com", "oriented": False, "skip_unknown": True,
                                                   "y_positions": "reversed", "m_is_mass": False})),
    notes="Text files of Starmac (P. Roperch, Géosciences Rennes): for each specimen a header line (Id:, in:, az:, "
          "dip:, str:, m:, com:) and one line per step, coded N0 (NRM), R and V (the two heatings of the "
          "Thellier-Thellier protocol, the field along +z and −z), P (pTRM check), X+, X−, Y+, Y− and Z (TRM "
          "anisotropy), L and Q (cooling rate). Every measurement is kept, in the order of the file."))

_add(Format(
    "jr6_txt", "JR6 (.txt)", convert.jr6_txt,
    fields=(LOCATION, SAMP_CON, JR6_SPECNUM, LAT, LON, NOAVE,
            USER, replace(VOLUME, help="Used to convert the magnetization in the file (A/m) to moment."), JR6_STEPS,
            ORIENTATION_METHODS, TIMEZONE),
    kwargs={"unlabelled_steps": "step_type"},
    extensions=(".txt",),
    examples=(("jr6_magic/AP12.txt", {}),),
    notes="AGICO REMA6 printouts (.txt), with a block of lines for each measurement. The directions in "
          "specimen coordinates are given to the nearest degree: the .jr6 file of the same measurements, converted "
          "with JR6 (.jr6), is more precise."))

_add(Format(
    "utrecht", "Utrecht", convert.utrecht,
    fields=(LOCATION, replace(SAMP_CON, default="2"),
            replace(SPECNUM, help=SPECNUM.help + " Utrecht names (KO_86.1) are usually specimen = sample, which keeps "
                    "the orientation each header line gives its specimen."),
            LAT, LON, NOAVE, ORIENTATION_METHODS,
            replace(LABFIELD, help="DC field of the in-field steps; 0 for none."), PHI, THETA,
            Field("meas_n_orient", "int", "Orientations per measurement", "Number of positions each step was "
                  "measured in.", default=8),
            Field("dmy_flag", "bool", "Dates are day-month-year", "Rather than month-day-year. A file whose dates "
                  "read only the other way is read that way, with a warning.", default=False)),
    extensions=(".af", ".th", ".dat"),
    examples=(("utrecht_magic/Utrecht_Example.af", {}),),
    notes="Utrecht magnetometer files (.af, .th): a header line for each specimen (name, sample azimuth and plunge, "
          "volume, bedding strike and dip), then its steps."))

_add(Format(
    "bgc", "BGC", convert.bgc,
    fields=(LOCATION, Field("site", "text", "Site name", "Puts the whole file in this site. Leave blank to read the site from the names."),
            SAMP_CON, SPECNUM, NOAVE, USER, VOLUME,
            replace(ORIENTATION_METHODS, help="How the samples were oriented. SO-CMD-NORTH (the local declination "
                    "in the file is added to the azimuths) is always written."),
            Field("timezone", "text", "Time zone", TIMEZONE.help, default="US/Pacific")),
    examples=(("bgc_magic/96MT.05.01", {}),),
    notes="Berkeley Geochronology Center format; one file per specimen. The sample azimuth is the one in the file "
          "plus its local declination (Lcl Dcl)."))

_add(Format(
    "mini", "MINI", convert.mini,
    fields=(Field("meth_code", "choice", "Experiment", "The type of step in each name (J-99-1_50). Required, as the file "
                  "does not specify it.", required=True,
                  choices=(("AF", "AF demagnetization, steps in mT"), ("T", "thermal demagnetization, steps in °C"),
                           ("LP-NO", "NRM only"))),
            NOAVE, USER, VOLUME, INSTRUMENT),
    kwargs={"mag_file": "magfile", "instrument": "inst", "meth_code": "methcode"},
    outputs={"measurements": "meas_file", "specimens": None, "samples": None, "sites": None, "locations": None},
    examples=(("mini_magic/Peru_rev1.txt", {"meth_code": "AF"}),),
    notes="Yale minispin files, one line per measurement, named location-site-specimen_step (J-99-1_50). The "
          "location, site, sample and specimen are read from the names."))

def _tdt_naming(values: dict) -> dict:
    """``tdt``'s ``spec_name_con`` as the integer it compares with 1: the form's choice is the text '1' or '2'."""
    return {"spec_name_con": int(values.get("spec_name_con") or 1)}


_add(Format(
    "tdt", "TDT (ThellierTool)", convert.tdt,
    fields=(Field("experiment", "choice", "Experiment", "The experiment of every file in the folder (the files "
                  "do not say).", default="Thellier",
                  choices=(("Thellier", "Thellier-type paleointensity"), ("ATRM 6 pos", "anisotropy of TRM, 6 positions"))),
            LOCATION, USER,
            Field("lab_dec", "float", "Lab field declination", "In specimen coordinates. The .tdt files do not "
                  "record the direction of the lab field. Leave blank to infer it from the data: the mean direction "
                  "of the pTRMs gained at the in-field steps, or the nearest coordinate axis when within 15° of it "
                  "(+z when there is no pTRM to take it from). The conversion reports the direction it took.",
                  when=("experiment", ("Thellier",))),
            Field("lab_inc", "float", "Lab field inclination", "In specimen coordinates (90: along +z, −90: along "
                  "−z). Leave blank, with the declination, to infer the direction from the data.",
                  when=("experiment", ("Thellier",))),
            Field("moment_units", "choice", "Moment units", "As written in the files: mA/m and A/m are "
                  "magnetizations, emu and A m² moments.", default="mA/m",
                  choices=(("mA/m", "mA/m"), ("A/m", "A/m"), ("emu", "emu"), ("Am^2", "A m²"))),
            Field("spec_name_con", "choice", "Specimen name from", "The specimen name in the first column of the "
                  "rows, or the name of the file.", default="1",
                  choices=(("1", "the first column"), ("2", "the file name"))),
            Field("samp_name_con", "choice", "Sample name is", "How the sample name is derived from the specimen name.",
                  default="sample=specimen",
                  choices=(("sample=specimen", "the specimen name"), ("no. of terminate characters", "all but the last N characters"),
                           ("character delimited", "the part before a delimiter"))),
            Field("samp_name_chars", "text", "… N or delimiter", "The number of characters to remove, or the delimiter.",
                  default="0", when=("samp_name_con", ("no. of terminate characters", "character delimited"))),
            Field("site_name_con", "choice", "Site name is", "How the site name is derived from the sample name.",
                  default="site=sample",
                  choices=(("site=sample", "the sample name"), ("no. of terminate characters", "all but the last N characters"),
                           ("character delimited", "the part before a delimiter"))),
            Field("site_name_chars", "text", "… N or delimiter", "The number of characters to remove, or the delimiter.",
                  default="0", when=("site_name_con", ("no. of terminate characters", "character delimited"))),
            replace(VOLUME, help="Used to convert magnetizations in mA/m to moments (A/m is written as a "
                    "magnetization).", when=("moment_units", ("mA/m",)))),
    kwargs={"experiment": "experiment_name"}, prepare=_tdt_naming,
    file_kw="input_dir_path", output_dir_kw="output_dir_path", takes_directory=True,
    outputs={"measurements": "meas_file_name", "specimens": "spec_file_name", "samples": "samp_file_name",
             "sites": "site_file_name", "locations": "loc_file_name"},
    extensions=(".tdt",),
    examples=(("tdt_magic", {}),),
    notes="ThellierTool files (.tdt), one specimen per file. Every .tdt file in the folder is converted at once. "
          "A file whose steps are labelled with a temperature and C (125C, as a measurement session labels them) "
          "instead of ThellierTool codes (125.00, 125.11) is left out, with a message."))

LIVDB_NAMING = (("sample=specimen", "the specimen name"), ("no. of terminate characters", "all but the last N characters"),
                ("character delimited", "the part before the last delimiter"))
_add(Format(
    "livdb", "Livdb (Liverpool)", convert.livdb,
    fields=(LOCATION,
            Field("samp_name_con", "choice", "Sample name is", "How the sample name is derived from the specimen name.",
                  default="sample=specimen", choices=LIVDB_NAMING),
            Field("samp_num_chars", "text", "… N or delimiter", "The number of characters to remove, or the delimiter.",
                  default="0", when=("samp_name_con", ("no. of terminate characters", "character delimited"))),
            Field("site_name_con", "choice", "Site name is", "How the site name is derived from the sample name.",
                  default="site=sample", choices=(("site=sample", "the sample name"),) + LIVDB_NAMING[1:]),
            Field("site_num_chars", "text", "… N or delimiter", "The number of characters to remove, or the delimiter.",
                  default="0", when=("site_name_con", ("no. of terminate characters", "character delimited")))),
    kwargs={"location": "location_name"},
    file_kw="input_dir_path", output_dir_kw="output_dir_path", takes_directory=True,
    outputs={"measurements": "meas_out", "specimens": "spec_out", "samples": "samp_out",
             "sites": "site_out", "locations": "loc_out"},
    extensions=(".livdb", ".livdb.csv"),
    examples=(("livdb_magic/TH_IZZI+", {"location": "ATPI"}), ("livdb_magic/MW_IZZI+andC++", {"location": "NVPA"}),
              ("livdb_magic/MW_P", {"location": "Perp"})),
    notes="Liverpool Livdb exports (.livdb or .csv) of thermal and microwave paleointensity experiments. Every "
          "such file in the directory is converted at once, so keep one location per directory."))

_add(Format(
    "agm", "AGM / VSM (MicroMag)", convert.agm,
    fields=(LOCATION, SAMP_CON, SPECNUM, USER, INSTRUMENT,
            Field("specimen", "text", "Specimen name", "Leave blank to use the file name."),
            Field("fmt", "choice", "File layout", "A MicroMag file is read as its header says (2900 ASCII or the "
                  "current layout); a file of two columns has no header.", default="new",
                  choices=(("new", "MicroMag file with a header"), ("xy", "two columns: field, moment"))),
            Field("units", "choice", "Units in the file", "Of the field and the moment.", default="cgs",
                  choices=(("cgs", "cgs: Oe, emu"), ("SI", "SI: T, A m²"))),
            Field("bak", "bool", "Backfield (IRM) curve", "The file is a DCD (backfield) curve rather than a hysteresis loop. Its "
                  "remanence column is written. Not needed for current MicroMag files, whose second line names "
                  "the curve (DCD or IRM acquisition).", default=False)),
    file_kw="agm_file",
    suggest=_agm_curves,
    outputs={"measurements": "meas_outfile", "specimens": "spec_outfile", "samples": "samp_outfile",
             "sites": "site_outfile", "locations": "loc_outfile"},
    extensions=(".agm", ".irm", ".hys", ".dcd"),
    examples=(("agm_magic/agm_magic_example.agm", {}),
              ("agm_magic/agm_magic_example.irm", {"bak": True, "instrument": "SIO-FLO"})),
    notes="MicroMag AGM and VSM files, one curve per file. A hysteresis loop and a backfield curve of a current "
          "MicroMag file are told apart by the file; for other files, convert the backfield curves separately with "
          "“Backfield (IRM) curve”."))

_add(Format(
    "vftb", "VFTB (Petersen)", convert.vftb,
    fields=(LOCATION, replace(SAMP_CON, default="5"), SPECNUM, USER,
            INSTRUMENT, Field("specimen", "text", "Specimen name", "Leave blank to use the file name."),
            Field("experiment_type", "choice", "Curve", "The kind of curve in the files. From the extension, a file "
                  "that is not .rmp, .irm, .coe or .hys is read as a thermomagnetic curve.", default="",
                  choices=(("", "from the file extension (.rmp, .irm, .coe, .hys)"),
                           ("thermomagnetic", "thermomagnetic curve (LP-IMT)"), ("irm", "IRM acquisition (LP-IRM)"),
                           ("backfield", "backfield (LP-IRM-DCD)"), ("hysteresis", "hysteresis loop (LP-HYS)"))),
            Field("units", "choice", "Field units", "Used only when the column headings do not give the units.", default="cgs",
                  choices=(("cgs", "Oe"), ("SI", "tesla")))),
    file_kw="vftb_file",
    outputs={"measurements": "meas_outfile", "specimens": "spec_outfile", "samples": "samp_outfile",
             "sites": "site_outfile", "locations": "loc_outfile"},
    extensions=(".rmp", ".irm", ".coe", ".hys", ".curie", ".vftb"),
    examples=(("vftb_magic/PRG1-2.rmp", {}), ("vftb_magic/PRG1-2.hys", {}), ("vftb_magic/PRG1-2.coe", {})),
    notes="Variable Field Translation Balance exports, one curve per file: .rmp thermomagnetic, .irm IRM "
          "acquisition, .coe backfield and .hys hysteresis."))

_add(Format(
    "mst", "Curie balance (M–T)", convert.mst,
    fields=(Field("spec_name", "text", "Specimen name", "The file does not name its specimen.", required=True),
            LOCATION, SAMP_CON, SPECNUM, USER,
            Field("labfield", "float", "Applied field (T)", "The field the magnetization was measured in.",
                  default=0.5)),
    file_kw="infile",
    outputs={"measurements": "meas_file", "specimens": None, "samples": None, "sites": None, "locations": None},
    examples=(("mst_magic/curie_example.dat", {"spec_name": "curie1"}),),
    notes="Two columns, temperature (°C) and magnetization, of one specimen per file."))

_add(Format(
    "s_magic", "Anisotropy tensors (.s)", convert.s_magic,
    fields=(Field("atype", "choice", "Anisotropy type", "What the tensors are: anisotropy of susceptibility, of "
                  "ARM or of TRM.", default="AMS",
                  choices=(("AMS", "AMS"), ("AARM", "AARM"), ("ATRM", "ATRM"))),
            Field("coord_type", "choice", "Coordinates", "The coordinate system of the tensors in the file.", default="s",
                  choices=(("s", "specimen"), ("g", "geographic"), ("t", "tilt corrected"))),
            Field("name_in_file", "bool", "Specimen name first on each line", "Each line starts with the specimen "
                  "name, then the six elements.", default=False),
            Field("spec", "text", "Specimen name", "The lines do not name their specimen: with one line, the "
                  "tensor is given this name; with several, each is a specimen of its own, named after it (name_1, "
                  "name_2 … in the order of the lines), with the sample and site of this name.", default="unknown",
                  when=("name_in_file", (False,))),
            Field("sigma", "bool", "Last column is sigma", "A seventh number on each line is the standard deviation.",
                  default=False),
            Field("sitename", "text", "Site name", "Puts every specimen of the file in this site. Leave blank to "
                  "read the site from the names with the naming convention."),
            SAMP_CON, SPECNUM, LOCATION, USER),
    file_kw="sfile",
    suggest=_s_layout,
    outputs={"specimens": "anisfile", "samples": None, "sites": None},
    extensions=(".s",),
    examples=(("s_magic/s_magic_example.dat", {}),),
    notes="Six tensor elements per line (X11 X22 X33 X12 X23 X13), as written by k15_s and the AGICO exports."))

_add(Format(
    "iodp_samples", "IODP samples (LIMS)", convert.iodp_samples_csv,
    fields=(Field("comp_depth_key", "text", "Composite depth column",
                  "Blank: the CCSF (composite depth) column of the file, if it has one. Name another CCSF column "
                  "here if there are several. CSF-A is the core depth; CSF-A and CSF-B are never taken as "
                  "composite depth."),
            LAT, LON,
            Field("exp_name", "text", "Expedition", "For the locations table."),
            Field("exp_desc", "text", "Expedition description", "For the locations table (e.g. Iceberg Alley)."),
            Field("age_low", "float", "Youngest age (Ma)", "Leave blank if not known."),
            Field("age_high", "float", "Oldest age (Ma)", "Leave blank if not known.")),
    file_kw="lims_sample_file",
    outputs={"specimens": "spec_file", "samples": "samp_file", "sites": "site_file", "locations": "loc_file"},
    extensions=(".csv",),
    examples=(("../iodp_magic/U999A/samples_17_5_2019.csv", {"lat": -56.557775, "lon": -42.64212833333333}),),
    notes="The LIMS sample report. Convert it first: the discrete, JR6 and KLY4S reports are matched to the "
          "specimens it creates. Keep the reports in the same folder, as Convert lists the files of one folder."))

_add(Format(
    "iodp_srm", "IODP SRM section (LORE)", convert.iodp_srm_lore,
    fields=(Field("comp_depth_key", "text", "Composite depth column",
                  "Blank: the CCSF (composite depth) column of the file, if it has one. Name another CCSF column "
                  "here if there are several. CSF-A is the core depth; CSF-A and CSF-B are never taken as "
                  "composite depth."), LAT, LON, NOAVE),
    file_kw="srm_file",
    outputs={"measurements": "meas_file", "specimens": "spec_file", "samples": "samp_file", "sites": "site_file"},
    extensions=(".csv",),
    examples=(("../iodp_magic/U999A/SRM_archive_data/srmsection_17_5_2019.csv", {"lat": -56.557775, "lon": -42.64212833333333}),),
    notes="Archive-half section measurements. Creates specimens, samples and sites for the section pieces."))

IODP_VOLUME = Field("volume", "float", "Specimen volume (cm³)",
                    "Leave blank to use the volume LIMS used for the intensities (moment / intensity in the file) or, if "
                    "there is none, the volume in the specimens table.")

def _is_dscr_extended(path: str) -> bool:
    """Whether a file is the extended SRM discrete report of LIMS, which gives each test's offline treatment
    (ARM, IRM) in its comments: a .csv with the columns 'test test_number' and 'comments'."""
    if not path.lower().endswith(".csv"):
        return False
    try:
        with open(path, encoding="utf-8-sig", errors="replace") as fh:
            header = {h.strip().strip('"').lower() for h in next(csv.reader([fh.readline()]), [])}
    except OSError:
        return False
    return {"test test_number", "comments"} <= header


def _iodp_dscr_file(path: str, values: dict, kwargs: dict) -> dict:
    """For one SRM discrete report: the extended report beside it, when the form asks for it (``dscr_ex_file`` a
    yes or no) and there is one; the measurements after offline treatments then go to the measurements table
    with the others."""
    kwargs = dict(kwargs)
    wanted = kwargs.pop("dscr_ex_file", False)
    if wanted is True or str(wanted).lower() == "true":
        extended = _beside(path, _is_dscr_extended)
        if len(extended) == 1:
            kwargs["dscr_ex_file"] = extended[0]
            kwargs["offline_meas_file"] = kwargs.get("meas_file", "measurements.txt")
            print(f"Offline treatments from the extended report beside it: {os.path.basename(extended[0])}")
        elif extended:
            print("-W- more than one extended report beside it (" + ", ".join(os.path.basename(e) for e in extended)
                  + "): offline treatments are not read")
    return kwargs


_add(Format(
    "iodp_dscr", "IODP SRM discrete (LORE)", convert.iodp_dscr_lore,
    fields=(IODP_VOLUME, NOAVE,
            Field("dscr_ex_file", "bool", "Read the extended report beside it",
                  "The extended SRM discrete report of LIMS (columns “test test_number” and “comments”) gives the "
                  "offline treatments (ARM, IRM) of the measurements that followed them. Without it those "
                  "measurements are read as AF demagnetization steps.", default=True)),
    prepare_file=_iodp_dscr_file,
    file_kw="dscr_file",
    outputs={"measurements": "meas_file"},
    needs={"specimens": "spec_file"},
    extensions=(".csv",),
    examples=(("../iodp_magic/U999A/SRM_discrete_data/srmdiscrete_17_5_2019.csv", {}),),
    notes="Convert the LIMS sample report with “IODP samples (LIMS)” first, in this folder; this report is then "
          "added to its tables with “Add to existing tables”. The extended report of the same measurements, in "
          "this folder too, gives their offline treatments (ARM, IRM)."))

_add(Format(
    "iodp_jr6", "IODP JR6 (LORE)", convert.iodp_jr6_lore,
    fields=(IODP_VOLUME,
            Field("dc_field", "float", "ARM DC field (T)", "DC bias field of the ARM steps, if the file has any.",
                  default=5e-05), SPECNUM, NOAVE),
    file_kw="jr6_file",
    outputs={"measurements": "meas_file"},
    needs={"specimens": "spec_file"},
    extensions=(".csv",),
    examples=(("../iodp_magic/U999A/JR6_data/spinner_17_5_2019.csv", {}),),
    notes="Convert the LIMS sample report with “IODP samples (LIMS)” first, in this folder; this report is then "
          "added to its tables with “Add to existing tables”."))

_add(Format(
    "iodp_kly4s", "IODP KLY4S (LORE)", convert.iodp_kly4s_lore,
    fields=(Field("instrument", "text", "Instrument", INSTRUMENT.help, default="IODP-KLY4S"),
            Field("actual_volume", "float", "Actual volume (cm³)",
                  "The shipboard software assumes a nominal volume of 8 or 10 cm³. Enter the actual volume to "
                  "rescale.")),
    file_kw="kly4s_file",
    outputs={"measurements": "meas_out", "specimens": "spec_out"},
    needs={"specimens": "spec_infile"},
    extensions=(".csv",),
    examples=(("../iodp_magic/U999A/KLY4S_data/ex-kappa_17_5_2019.csv", {}),),
    notes="The LORE 'ex-kappa' report: bulk susceptibility and the AMS tensor per specimen. Convert the "
          "LIMS sample report with “IODP samples (LIMS)” first, in this folder. The tensors open in Anisotropy."))

_add(Format(
    "iodp_srm_lims", "IODP SRM (Janus, older LIMS)", convert.iodp_srm,
    fields=(Field("comp_depth_key", "text", "Composite depth column",
                  "Blank: the CCSF (composite depth) column of the file, if it has one. CSF-A is the core depth; "
                  "CSF-A and CSF-B are never taken as composite depth."), LAT, LON, NOAVE),
    file_kw="csv_file",
    extensions=(".csv",),
    examples=(("iodp_srm_magic/IODP_Janus_312_U1256.csv", {}),
              ("iodp_srm_magic/IODP_LIMS_SRMdiscrete_344_1414A.csv", {}),
              ("../iodp_magic/Zenodo_352/352-U1439C-SRM-SECT_19R-3.csv", {})),
    notes="Section-half and discrete exports with a Demag level (mT) column and background & tray corrected "
          "directions. Where the file gives Depth CSF-A, each interval is its own specimen, sample and site, with "
          "core_depth (and composite_depth from a CCSF column); otherwise samples are cores and sites holes, "
          "without depths. The volume is the one LIMS used (raw moment / raw intensity)."))


# ----- Kappabridge exports: anisotropy of susceptibility, opened by the Anisotropy app ---------------

KLY_INSTRUMENT = Field("instrument", "text", "Instrument", INSTRUMENT.help, default="SIO-KLY4S")
SUFAR_OR_CON = Field("or_con", "choice", "Orientation convention",
                     "Leave 'as written in the file' to apply the AGICO orientation parameters (P1–P4) in the file. "
                     "Otherwise the azimuth and dip are read with this convention and P1–P3 are not used."
                     + ORIENTATION_CONVENTIONS_HELP,
                     default="", choices=(("", "as written in the file"), *OR_CON.choices))
STATIC_15 = Field("static_15_position_mode", "bool", "Static 15-position mode",
                  "The file is from the static (not spinning) 15-position measurement scheme.", default=False)
SPECNAME_FROM_FILE = Field("specname", "bool", "Specimen name from the file name",
                           "Use the file name (without the extension) as the specimen name instead of the name inside the file.", default=False)
PRESERVE_CASE = Field("preserve_case", "bool", "Keep the case of names",
                      "Uncheck to convert specimen, sample and site names to lower case, as the command-line converter does.",
                      default=True)

_add(Format(
    "k15", "Kappabridge 15-position (.k15)", convert.k15,
    fields=(LOCATION, SAMP_CON, SPECNUM),
    kwargs={"samp_con": "sample_naming_con"},
    file_kw="k15file",
    outputs={"measurements": "meas_file", "specimens": "aniso_outfile", "samples": "samp_file", "sites": "site_file"},
    extensions=(".k15", ".dat", ".txt"),
    examples=(("k15_magic/k15_example.dat", {"location": "Trinidad"}),),
    notes="Jelinek's 15-position scheme: for each specimen, a line 'specimen [azimuth plunge strike dip]' followed "
          "by three lines of five susceptibilities. Writes the 15 measurements and the tensor (aniso_s) of each "
          "specimen in specimen coordinates and, when the orientations are given, in geographic and "
          "tilt-corrected coordinates."))

def _beside(path: str, wanted: Callable[[str], bool]) -> List[str]:
    """The other files in the folder of ``path`` for which ``wanted(their path)`` is true, by name."""
    folder = os.path.dirname(path) or "."
    found = []
    for name in sorted(os.listdir(folder)):
        other = os.path.join(folder, name)
        if (other != path and os.path.isfile(other) and not name.startswith("._")
                and not name.lower().endswith(_NOT_LAB_FILES) and wanted(other)):
            found.append(other)
    return found


def _kly4s_file(path: str, values: dict, kwargs: dict) -> dict:
    """For one KLY4S file: the sample orientations of the AzDip file beside it, when the form asks for them
    (``azdip_infile`` a yes or no) and there is one AzDip file in the folder."""
    kwargs = dict(kwargs)
    wanted = kwargs.pop("azdip_infile", False)
    if wanted is True or str(wanted).lower() == "true":
        azdip = _beside(path, lambda other: recognise_file(other) == "azdip")
        if len(azdip) == 1:
            kwargs["azdip_infile"] = azdip[0]
            print(f"Sample orientations from the AzDip file beside it: {os.path.basename(azdip[0])}")
        elif azdip:
            print("-W- more than one AzDip file beside it (" + ", ".join(os.path.basename(a) for a in azdip) +
                  "): no sample orientations")
    return kwargs


_add(Format(
    "kly4s", "KLY4S (SIO LabView)", convert.kly4s,
    fields=(LOCATION, SAMP_CON, SPECNUM, USER, KLY_INSTRUMENT,
            Field("azdip_infile", "bool", "Read the AzDip file beside it",
                  "The sample orientations of the AzDip file in the same folder (sample, azimuth, plunge, bedding dip "
                  "direction, bedding dip) are written to the samples table and give the tensors in geographic and "
                  "tilt-corrected coordinates.", default=True),
            replace(OR_CON, default="5", help="How the azimuth and plunge of the AzDip file give the orientation of "
                    "the lab arrow." + ORIENTATION_CONVENTIONS_HELP, when=("azdip_infile", (True,)))),
    kwargs={"location": "locname", "instrument": "inst"},
    prepare_file=_kly4s_file,
    file_kw="infile",
    outputs={"measurements": "measfile", "specimens": "spec_outfile", "samples": "samp_outfile", "sites": "site_outfile"},
    extensions=(".dat", ".txt"),
    examples=(("kly4s_magic/KLY4S_magic_example.dat", {"location": "IODP Expedition 318"}),),
    notes="One line per specimen, as written by the SIO KLY4S LabView program (normalized tensor, bulk "
          "susceptibility, temperature, field, date, operator). Writes the bulk susceptibility measurement and the "
          "tensor of each specimen in specimen coordinates. The file has no sample orientations: an AzDip file in "
          "the same folder gives them, or convert a field notebook afterwards, with “Add to existing tables”."))

_add(Format(
    "sufar4", "AGICO anisotropy report: SUFAR, SAFYR (.asc)", convert.sufar4,
    fields=(LOCATION, SAMP_CON, SPECNUM, SUFAR_OR_CON, STATIC_15, SPECNAME_FROM_FILE, PRESERVE_CASE, USER, INSTRUMENT),
    kwargs={"location": "locname", "samp_con": "sample_naming_con"},
    file_kw="ascfile",
    outputs={"measurements": "meas_output", "specimens": "spec_outfile", "samples": "samp_outfile", "sites": "site_outfile"},
    extensions=(".asc", ".txt"),
    examples=(("sufar_asc_magic/sufar4-asc_magic_example.txt", {"location": "IODP Expedition 318"}),),
    notes="The ASCII report written by the AGICO SUFAR and SAFYR programs for a Kappabridge (one or more specimens "
          "per file). Writes the bulk susceptibility measurement, the tensor of each specimen using the orientation "
          "in the file, and the sample orientation entered by the operator."))


# ----- field notebooks: the samples and sites, before any measurement ------------------------------

ORIENT_CON = Field("or_con", "choice", "Orientation convention",
                   "How mag_azimuth and field_dip in the notebook give the orientation of the lab arrow."
                   + ORIENTATION_CONVENTIONS_HELP[:-1] + "; 8, the azimuth − 180 and the hade.",
                   default="1", choices=ORIENTATION_CONVENTIONS + (("8", "8 · azimuth − 180; dip = 90 − hade"),))
AZIMUTH_DECLINATION = Field("azimuth_declination", "choice", "Declination correction of the sample azimuths",
                            "Added to the magnetic compass azimuths (mag_azimuth, mag_az_bs) to give true north.",
                            default="igrf",
                            choices=(("igrf", "IGRF declination at each sample's latitude, longitude and date"),
                                     ("value", "the declination I give below"),
                                     ("none", "none: the azimuths are already corrected to true north")))
AZIMUTH_DECLINATION_VALUE = Field("azimuth_declination_value", "float", "Azimuth declination (°)",
                                  "East positive. Added to every magnetic compass azimuth.", required=True,
                                  when=("azimuth_declination", ("value",)))
BEDDING_DECLINATION = Field("bedding_declination", "choice", "Declination correction of the bedding",
                            "Added to the bedding dip directions (bedding_dip_direction) to give true north.",
                            default="igrf",
                            choices=(("igrf", "IGRF declination at each sample's latitude, longitude and date"),
                                     ("value", "the declination I give below"),
                                     ("none", "none: the dip directions are already corrected to true north")))
BEDDING_DECLINATION_VALUE = Field("bedding_declination_value", "float", "Bedding declination (°)",
                                  "East positive. Added to every bedding dip direction.", required=True,
                                  when=("bedding_declination", ("value",)))
HOURS_FROM_GMT = Field("hours_from_gmt", "float", "Hours from GMT",
                       "Subtracted from the notebook times (hh:mm) to get GMT, for sun compass azimuths.", default=0)
AVERAGE_BEDDING = Field("average_bedding", "bool", "Average the bedding",
                        "Assign the Fisher mean of the bedding poles in the file to every sample.", default=False)


def _orient_declinations(path: str, values: dict, kwargs: dict) -> dict:
    """The two declination corrections of ``orientation_magic``: ``igrf``, ``none``, or the value given for
    'the declination I give'; a choice of a value with none given is not converted."""
    kwargs = dict(kwargs)
    for name, label in (("azimuth_declination", "azimuth"), ("bedding_declination", "bedding")):
        choice = values.get(name)
        choice = "igrf" if _blank(choice) else choice
        if choice == "value":
            value = values.get(name + "_value")
            if _blank(value):
                raise NotConverted(f"The {label} declination correction is 'the declination I give', but no "
                                   f"declination is given.")
            kwargs[name] = float(value)
        else:
            kwargs[name] = choice
    return kwargs


def _azdip_naming(values: dict) -> dict:
    """``azdip_magic`` takes the naming code and its character count as two arguments."""
    code = naming_code(values.get("samp_con") or "1")
    if "-" in code:
        samp_con, z = code.split("-", 1)
        return {"samp_con": samp_con, "Z": int(z)}
    return {"samp_con": code, "Z": 1}


_add(Format(
    "orient", "Orientation file (field notebook)", Deferred("pmagpy.ipmag", "orientation_magic"),
    fields=(ORIENT_CON, AZIMUTH_DECLINATION, AZIMUTH_DECLINATION_VALUE, BEDDING_DECLINATION,
            BEDDING_DECLINATION_VALUE, SAMP_CON, HOURS_FROM_GMT,
            GMETHS,
            AVERAGE_BEDDING),
    kwargs={"gmeths": "method_codes"},
    prepare_file=_orient_declinations,
    file_kw="orient_file", output_dir_kw="output_dir_path",
    outputs={"samples": "samp_file", "sites": "site_file"},
    replaces=("samples", "sites"),
    extensions=(".txt", ".tsv", ".dat"),
    examples=(("../orientation_magic/orient_example.txt", {"gmeths": "FS-FD"}),),
    notes="PmagPy's tab-delimited field notebook: 'tab <location>' on the first line, then sample_name, "
          "mag_azimuth, field_dip, date, lat, long, bedding and other columns. Blank cells take the value of the "
          "row above. Writes the samples and sites tables (and images). The measurements are converted from the "
          "lab files afterwards."))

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
    notes="Space-delimited 'sample azimuth dip strike dip' lines, with azimuths already corrected to true north. "
          "The azimuth and dip are those of the drill direction (dip from the horizontal), read with orientation "
          "convention 5 (lab arrow dip = dip − 90), and the bedding is strike and dip with the right-hand rule "
          "(dip direction = strike + 90). Writes samples only."))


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
                  "Treat each .col file (collection) as a site, or read the site from the sample names.", default="",
                  choices=(("", "each .col file is a site"),))
NOT_SPECIFIED = "Not Specified"

_add(Format(
    "col", "Paleomagnetism.org (.col)", convert.col,
    fields=(
        Field("location", "text", "Location name", "A single location that includes every site of the study.",
              default="unknown"),
        COL_SITES,
        Field("demag", "choice", "Demagnetization type", "Used for specimens whose file does not give it and "
              "whose step labels (20mT, 350C) do not show it.", default="",
              choices=(("", "from the files (stop if not given)"), ("AF", "alternating field"), ("T", "thermal"))),
        Field("location_type", "choice", "Location type", "The type of the study's location.", default="",
              choices=(("", "from the specimens (outcrop, section or region)"),),
              vocabulary="locations.location_type"),
        Field("lat", "float", "Latitude", "Used for specimens whose file gives no position."),
        Field("lon", "float", "Longitude", "Used for specimens whose file gives no position; east positive."),
        Field("age", "float", "Age (Ma)", "Used for specimens whose file gives no age."),
        Field("age_low", "float", "Age, lower bound (Ma)", "With the age."),
        Field("age_high", "float", "Age, upper bound (Ma)", "With the age."),
        Field("geologic_classes", "codes", "Geologic classes", "Used for samples and sites whose specimens give none.",
              default=NOT_SPECIFIED, vocabulary="sites.geologic_classes"),
        Field("geologic_types", "codes", "Geologic types", "Used for the sites (Paleomagnetism.org files do not record them).",
              default=NOT_SPECIFIED, vocabulary="sites.geologic_types"),
        Field("lithologies", "codes", "Lithologies", "Used for samples and sites whose specimens give none. "
              "If left empty, MagIC asks for them at upload.", vocabulary="sites.lithologies"),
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
    notes="Collection files saved by Paleomagnetism.org. Choose all the files of the study. They are converted "
          "together, so that a site can span several files and a single location includes all of them. The fits "
          "made in Paleomagnetism.org are written to the specimens table, and the site and location means are "
          "calculated from these fits without fitting again."))

