"""
The scripts PmagPy Intensity's "Show code" shows.

Each holds to the contract of :mod:`pmagpy_panel.code`: it imports only
PmagPy's core, starts from the study's folder, reads its MagIC tables (the
numbers exactly as written), writes out every choice the analyst made -- the
steps flagged, the bounds, the corrections, the criteria, the anisotropy
policy -- and calls the functions the application calls
(:mod:`pmagpy.pint_measurements`, :mod:`pmagpy.pint_stats`), drawing with the
figures it draws (:mod:`pmagpy.pmagplotlib_interactive`). Run on the same
tables it gives the panel's numbers and figures; pointed at another study, it
does the same analysis there.

A view of the whole study reads its interpretations from a MagIC specimens
table: the study's own when it gives the results the session holds, otherwise
one the session writes for the script (:meth:`Session.code_specimens_file`).
"""
from __future__ import annotations

from typing import List, Optional

import numpy as np

import pmagpy.paleointensity as pint
from pmagpy import pint_measurements as pim
from pmagpy import pint_stats as ps
from pmagpy_panel import code
from pmagpy_app_magic_tools import magic_project as mp

#: the imports every script starts with
IMPORTS = ["import dataclasses", "import os", "", "import numpy as np", "import pandas as pd", "",
           "from pmagpy import pint_measurements as pim", "from pmagpy import pint_stats as ps"]
#: and a script that draws
FIGURE_IMPORTS = ["from bokeh.io import show            # in a notebook, call bokeh.io.output_notebook() first",
                  "from bokeh.layouts import column, row",
                  "from pmagpy import pmagplotlib_interactive as pmagplotlib_i"]
#: how a script reads a table: the numbers exactly as written (round trip), as the application reads them
READ = ["def read(table):",
        '    """A MagIC table of the study (None when the study has none)."""',
        '    path = os.path.join(directory, table + ".txt")',
        '    if not os.path.exists(path):',
        '        return None',
        '    return pd.read_csv(path, sep="\\t", skiprows=1, float_precision="round_trip")']


def reading(data: pint.PintData, directory: Optional[str], figures: bool = False) -> List[str]:
    """The lines that read the study, flag the steps the analyst flagged, and read its specimens."""
    lines = [code.directory_line(directory), "", *IMPORTS, *(FIGURE_IMPORTS if figures else []), "",
             *READ, "",
             'measurements, specimens_table, samples, sites = (read(t) for t in ("measurements", "specimens", '
             '"samples", "sites"))']
    lines += flag_lines(data)
    lines += ["specimens, _ = pim.read_specimens(measurements, specimens_table, samples, sites)"]
    lines += lab_field_lines(data)
    return lines


def lab_field_lines(data: pint.PintData) -> List[str]:
    """The specimens computed against the lab-field direction their pTRMs give, not the recorded one."""
    if not data.lab_field_used:
        return []
    by_direction = {}
    for name in data.specimen_names:
        if name in data.lab_field_used:
            by_direction.setdefault(tuple(float(v) for v in data.lab_field_used[name]), []).append(name)
    lines = ["# the lab-field direction (dec, inc in specimen coordinates) the pTRMs give, used in place of the",
             "# direction the measurements record (pim.lab_field_check compares them)"]
    for (dec, inc), names in by_direction.items():
        if len(names) == 1:
            lines.append(f"pim.use_lab_field_direction(specimens[{names[0]!r}], {code.literal((dec, inc))})")
        else:
            lines += [f"for name in {code.literal(names)}:",
                      f"    pim.use_lab_field_direction(specimens[name], {code.literal((dec, inc))})"]
    return lines


def flag_lines(data: pint.PintData, specimen: Optional[str] = None) -> List[str]:
    """The steps flagged in the session, where measurements.txt says otherwise, by row of the table."""
    changes = [c for c in data.step_flag_changes() if specimen is None or c["specimen"] == specimen]
    if not changes:
        return []
    lines = ["# the steps flagged here, where measurements.txt says otherwise (rows of the table, by position)"]
    for quality in ("b", "g"):
        rows = [c for c in changes if c["quality"] == quality]
        if rows:
            names = ", ".join(str(c["measurement"]) for c in rows[:4]) + (" ..." if len(rows) > 4 else "")
            lines.append(f"measurements.loc[{code.literal([c['meas_pos'] for c in rows])}, \"quality\"] = "
                         f"{quality!r}   # {names}")
    return lines


def criteria_lines(data: pint.PintData) -> List[str]:
    """``criteria = ...``: a published set by its name, the study's criteria table, or the set written out."""
    criteria = data.criteria
    registered = ps.CRITERIA_SETS.get(criteria.name)
    if criteria.name != "This study" and registered is criteria:
        return [f"criteria = ps.CRITERIA_SETS[{criteria.name!r}]"]
    if (registered is not None and registered.missing_check_fails and not criteria.missing_check_fails
            and (registered.specimen, registered.sample, registered.site)
            == (criteria.specimen, criteria.sample, criteria.site)):
        return ["# a check criterion with no check to test is reported as not tested, not as failing",
                "# (as Paterson et al., 2014, p. 1182, apply this set)",
                "import dataclasses",
                f"criteria = dataclasses.replace(ps.CRITERIA_SETS[{criteria.name!r}], missing_check_fails=False)"]
    if criteria is data.study_criteria:
        return ["# this study's own criteria table", 'criteria, _ = pim.criteria_from_table(read("criteria"))']
    lines = ["criteria = ps.CriteriaSet(", f"    {criteria.name!r},"]
    for level in ("specimen", "sample", "site"):
        crits = criteria.at(level)
        if crits:
            items = ", ".join(code.call("ps.Criterion", c.key, c.operation, c.value) for c in crits)
            lines.append(f"    {level}=({items},),")
    if criteria.missing_check_fails:
        lines.append("    missing_check_fails=True,  # a check criterion fails when there is no such check")
    elif registered is not None and registered.missing_check_fails:
        lines.append("    missing_check_fails=False,  # a check criterion with no check to test is not tested")
    lines.append(")")
    return lines


def policy_kwargs(data: pint.PintData) -> dict:
    """The anisotropy policy, as the keywords of ``pim.specimen_result``."""
    return {"alteration_limit": data.anisotropy_alteration_limit, "require_ftest": data.anisotropy_require_ftest}


def _bounds_comment(spec, imin: int, imax: int) -> str:
    return f"# Arai points {imin} to {imax}: {spec.temperature_label(imin)} to {spec.temperature_label(imax)}"


def specimen_result_lines(data: pint.PintData, name: str) -> List[str]:
    """One specimen: its auxiliary experiments, its segment and its corrected result."""
    spec = data.specimens[name]
    interp = data.interpretations.get(name)
    lines = ["", f"spec = specimens[{name!r}]",
             "# the anisotropy, NLT and cooling-rate experiments of its sample's specimens (a specimen without",
             "# a cooling-rate experiment of its own takes its sample's mean factor)",
             "same_sample = {n: s for n, s in specimens.items() if s.sample == spec.sample}",
             "aux = pim.auxiliary_experiments(measurements, same_sample, specimens_table, samples)",
             "", *criteria_lines(data)]
    if interp is None:
        return lines + [f"# {name}: no interpretation yet"]
    switches = {f"use_{kind}": getattr(interp, f"use_{kind}") for kind in pint.CORRECTION_KINDS}
    lines += ["", _bounds_comment(spec, interp.imin, interp.imax),
              "# each correction: None (used if available), True (always) or False (never)",
              code.assign("result", code.call(
                  "pim.specimen_result", code.Name("spec"), interp.imin, interp.imax, code.Name("criteria"),
                  anisotropy=code.Name(f"aux['anisotropy'].get({name!r})"),
                  nlt=code.Name(f"aux['nlt'].get({name!r})"),
                  cooling_rate=code.Name(f"aux['cooling_rate'].get({name!r})"),
                  **switches, anisotropy_type=interp.anisotropy_type, **policy_kwargs(data),
                  quality=interp.quality)),
              'print(f"{result.b_anc:.2f} ± {result.sigma:.2f} µT", "passes" if result.passed else '
              '"fails" if result.passed is False else "no criteria", result.failures)']
    return lines


def specimen_figure_lines(data: pint.PintData, name: str, normalize: bool, show_checks: bool) -> List[str]:
    """The five figures of the Specimen tab."""
    spec = data.specimens[name]
    interp = data.interpretations.get(name)
    bounds = None if interp is None else (interp.imin, interp.imax)
    stats = "result.stats" if interp is not None else "{}"
    lines = [""]
    orientation = spec.orientation
    if pmagplotlib_i_drawing_coordinates(spec) == pint.COORD_GEOGRAPHIC:
        lines += ["# the sample's orientation (samples.txt) turns the diagrams to geographic coordinates;",
                  "# every statistic is computed in specimen coordinates",
                  code.assign("spec.orientation", code.call("pmagplotlib_i.SampleOrientation",
                                                            float(orientation.azimuth), float(orientation.dip)))]
    lines += [code.assign("bounds", code.literal(bounds)),
              "arai = pmagplotlib_i.AraiPlot()",
              code.call("arai.update", code.Name("spec"), code.Name("bounds"), code.Name(stats),
                        normalize=normalize, show_checks=show_checks),
              "zijderveld = pmagplotlib_i.SpecimenZijderveldPlot()",
              "zijderveld.update(spec, bounds)",
              "net = pmagplotlib_i.StepNetPlot()",
              f"net.update(spec, bounds, {stats})",
              "decay = pmagplotlib_i.AraiDecayPlot()",
              "decay.update(spec, bounds)",
              "checks = pmagplotlib_i.ChecksPlot()",
              "checks.update(spec, bounds)",
              "show(row(arai.fig, column(row(zijderveld.fig, net.fig), row(decay.fig, checks.fig))))"]
    return lines


def pmagplotlib_i_drawing_coordinates(spec) -> int:
    from pmagpy import pmagplotlib_interactive as pmagplotlib_i
    return pmagplotlib_i.drawing_coordinates(spec)


def specimen_script(session, name: str) -> List[str]:
    """The Specimen tab: the result of one specimen's segment, and its five figures."""
    data = session.data
    return (reading(data, session.directory, figures=True) + specimen_result_lines(data, name)
            + specimen_figure_lines(data, name, session.normalize, session.show_checks))


def criteria_script(session, name: str) -> List[str]:
    """The Criteria tab: every statistic of the segment and its verdict under the criteria."""
    data = session.data
    spec = data.specimens[name]
    interp = data.interpretations.get(name)
    lines = reading(data, session.directory) + ["", f"spec = specimens[{name!r}]", "", *criteria_lines(data)]
    if interp is None:
        return lines + [f"# {name}: no interpretation yet"]
    return lines + ["", _bounds_comment(spec, interp.imin, interp.imax),
                    code.assign("stats", code.call("pim.statistics", code.Name("spec"), interp.imin, interp.imax,
                                                   code.Name("criteria.beta_threshold()"))),
                    code.assign("verdict", code.call("criteria.evaluate", code.Name("stats"), "specimen")),
                    "for test in verdict['rows']:",
                    "    print(test['criterion'], test['value'].text(), test['pass'])",
                    "print(verdict['passed'], verdict['failures'])",
                    "",
                    "# what any one of them is, and where it comes from",
                    "print(ps.describe('FRAC'))"]


def corrections_script(session, name: str) -> List[str]:
    """The Corrections tab: the specimen's tensors and experiments, its corrections, and the NLT and
    cooling-rate figures."""
    data = session.data
    lines = reading(data, session.directory, figures=True) + specimen_result_lines(data, name)
    lines += ["", "print(aux['anisotropy'].get(spec.name), aux['nlt'].get(spec.name), aux['cooling_rate'].get(spec.name))"]
    if data.interpretations.get(name) is not None:
        lines += ["for kind, correction in result.corrections.items():",
                  "    print(kind, 'applied' if correction.applied else correction.message, correction.factor)"]
    lines += ["", "nlt = pmagplotlib_i.NltPlot()", "nlt.update(aux['nlt'].get(spec.name), spec.blab)",
              "cooling = pmagplotlib_i.CoolingRatePlot()", "cooling.update(aux['cooling_rate'].get(spec.name))",
              "show(row(nlt.fig, cooling.fig))"]
    return lines


def study_lines(session, interpretations_file: Optional[str], why: List[str]) -> List[str]:
    """The results of every interpretation: auxiliary experiments, criteria, the interpretations table."""
    data = session.data
    lines = ["aux = pim.auxiliary_experiments(measurements, specimens, specimens_table, samples)",
             "", *criteria_lines(data), ""]
    if interpretations_file:
        lines += ["# the interpretations: the session as it is now, written for this code", *why,
                  code.assign("interpretation_rows", code.call("pd.read_csv", interpretations_file, sep="\t",
                                                               skiprows=1, float_precision="round_trip"))]
    else:
        lines += ["# the interpretations: the study's specimens table", *why, "interpretation_rows = specimens_table"]
    lines += ["interpretations, _ = pim.interpretations_from_specimens_table(interpretation_rows, specimens)",
              code.assign("results", code.call("pim.study_results", code.Name("specimens"),
                                               code.Name("interpretations"), code.Name("criteria"),
                                               code.Name("aux"), **policy_kwargs(data)))]
    stored = {i.specimen: float((i.stored or {}).get("int_abs")) for i in data.interpretations.values()
              if data.uses_stored(i) and np.isfinite(mp.to_float((i.stored or {}).get("int_abs")))}
    if stored:
        lines += ["# the means take these imported results as stored in specimens.txt (tesla): their recomputed",
                  "# values differ, and the stored values were kept",
                  code.assign("stored_int_abs", code.literal(dict(sorted(stored.items())))),
                  "means_results = [dataclasses.replace(r, b_anc=stored_int_abs[r.specimen] * 1e6)",
                  "                 if r.specimen in stored_int_abs else r for r in results]"]
    else:
        lines.append("means_results = results")
    return lines


def means_call(level: str, only_accepted: bool = True, weighted: bool = False, corrected_only: bool = False,
               include_rejected: bool = False, scatter_bound: bool = True) -> str:
    """``pim.group_means(...)`` with the positions the application uses."""
    kwargs = dict(only_accepted=only_accepted, weighted=weighted, corrected_only=corrected_only)
    if include_rejected:
        kwargs["include_rejected"] = True
    if not scatter_bound:
        kwargs["scatter_bound"] = False
    return code.call("pim.group_means", code.Name("means_results"), level, code.Name("criteria"), **kwargs,
                     site_coords=code.Name("pim.site_positions(sites, samples)"),
                     sample_coords=code.Name("pim.sample_positions(samples)"),
                     site_incs=code.Name("pim.site_inclinations(sites)" if level == "site" else "None"))


def group_script(session, level: str, only_accepted: bool, weighted: bool, corrected_only: bool,
                 group: Optional[str], interpretations_file: Optional[str], why: List[str]) -> List[str]:
    """The Groups tab: the means of a level, and the figure of one group."""
    data = session.data
    lines = reading(data, session.directory, figures=bool(group)) + [""] + \
        study_lines(session, interpretations_file, why)
    lines += ["", code.assign("means", means_call(level, only_accepted, weighted, corrected_only)), "print(means)"]
    if group and level == "location":
        lines += ["",
                  f"# the specimens of location {group}; its mean and scatter are of its site means",
                  f"members = [r for r in results if r.location == {group!r}]",
                  "accepted = {r.specimen for r in members if pim.is_accepted(r)}",
                  f"row = means[means['location'] == {group!r}].iloc[0]",
                  "plot = pmagplotlib_i.IntensityGroupPlot()",
                  "plot.update(members, mean=float(row['int_abs']),",
                  "            sd=float(row['int_abs_sigma']) if np.isfinite(row['int_abs_sigma']) else None,",
                  "            accepted=accepted)",
                  "show(plot.fig)"]
    elif group:
        lines += ["",
                  f"# the specimens of {level} {group}, the accepted ones' mean and scatter",
                  f"members = [r for r in results if r.{level} == {group!r}]",
                  "accepted = {r.specimen for r in members if pim.is_accepted(r)}",
                  "group = ps.group_statistics([r.b_anc for r in members if r.specimen in accepted and "
                  "np.isfinite(r.b_anc)])",
                  "plot = pmagplotlib_i.IntensityGroupPlot()",
                  "plot.update(members, mean=float(group['mean']) if group['mean'] else None,",
                  "            sd=float(group['sd']) if group['sd'] else None, accepted=accepted)",
                  "show(plot.fig)"]
    return lines


def export_script(session, levels, only_accepted: bool, weighted: bool, interpretations_file: Optional[str],
                  why: List[str]) -> List[str]:
    """The Export tab: the intensity rows written to the specimens, samples and sites tables, and the
    criteria; written to a folder of the script's own, never over the study's tables."""
    data = session.data
    lines = reading(data, session.directory) + ["import sys", "", "from pmagpy import pmag", ""] + \
        study_lines(session, interpretations_file, why)
    lines += ["",
              "# where to write: the first argument, or reproduced/ beside this script",
              "here = os.path.dirname(os.path.abspath(__file__))",
              "output = sys.argv[1] if len(sys.argv) > 1 else os.path.join(here, 'reproduced')",
              "os.makedirs(output, exist_ok=True)",
              code.assign("rows", code.call("pim.specimen_rows",
                                            code.Name("[r for r in results if pim.is_accepted(r)]"
                                                      if only_accepted else "results"),
                                            code.Name("specimens"), code.Name("criteria"),
                                            criteria_set_quality=data.criteria_set_quality)),
              "pmag.magic_write(os.path.join(output, 'specimens.txt'), rows.to_dict('records'), 'specimens')"]
    for level in levels:
        lines += [code.assign("means", means_call(level, include_rejected=True, weighted=weighted,
                                                  scatter_bound=False)),
                  code.assign("rows", code.call("pim.group_rows", code.Name("means"), level, code.Name("criteria"),
                                                weighted=weighted, specimens=code.Name("specimens"))),
                  f"pmag.magic_write(os.path.join(output, '{level}s.txt'), rows.to_dict('records'), '{level}s')"]
    lines += ["criteria_rows = pim.criteria_to_table(criteria)",
              "pmag.magic_write(os.path.join(output, 'criteria.txt'), criteria_rows.to_dict('records'), 'criteria')",
              "",
              "# these are the intensity rows; the export also stamps them (software, analysts) and merges them",
              "# into the study's tables, keeping every row it does not own"]
    return lines
