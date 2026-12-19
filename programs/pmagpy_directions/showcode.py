"""
"Show code" for PmagPy Directions: the script that gives a view's numbers and figure from the analyst's tables.

The scripts hold to the contract of :mod:`pmagpy_panel.code`: they import
only PmagPy's core, start from the study folder, write out every choice, and
call the core functions the application calls (``pmag.demag_step_table``,
``fit_demag_steps``, ``direction_means``, ``location_means``, ``mean_vgps``,
``common_polarity``) and the figures it draws with
(``pmagplotlib_interactive``). The Poles view's globe is the application's own;
its script draws the same VGPs, pole and sites on a cartopy orthographic map
(``ipmag.make_orthographic_map``).

A specimen's script reads ``measurements.txt``. The means and poles are formed
from the fits of the whole study, which the session holds and the tables may
not yet: their scripts read the fits from a table the application writes for
them (:func:`write_fits_table`), the session's fits at full precision with
the site, location and position of each specimen beside them.
"""
from __future__ import annotations

import os
from typing import Optional

import numpy as np
import pandas as pd

import pmagpy.demag as dc
from pmagpy_app_magic_tools import magic_project as mp
from pmagpy_panel import code, datasets, runtime

from .plots import LAND_COLOR, LAND_EDGE, MEAN_COLOR, OCEAN_COLOR, SITE_COLOR

#: the folder, in the PmagPy folder (``~/PmagPy``), that the fits tables of the means and poles scripts are
#: written to: one folder per study, never the study's own folder
CODE_DIR = "Show code"
FITS_TABLE = "fits.txt"
COORD_COMMENT = {dc.COORD_SPECIMEN: "specimen coordinates", dc.COORD_GEOGRAPHIC: "geographic coordinates",
                 dc.COORD_TILT: "tilt-corrected coordinates"}


def study_directory(session) -> Optional[str]:
    """The folder the analyst chose (the session may work on a copy of it); None in the browser,
    where the path is not the one on the analyst's computer."""
    if runtime.in_browser():
        return None
    return session.source_directory or session.directory


def _number(value) -> float:
    return round(float(value), 6)


# ---------------------------------------------------------------------------
# One specimen
# ---------------------------------------------------------------------------
def specimen_lines(session) -> list[str]:
    """The script of the Specimen view: the specimen's steps, its fits and the three plots."""
    s = session
    spec, coord = s.spec, s.active_coord
    steps = spec.steps
    lines = ["import os", "", "import pandas as pd", "from bokeh.io import show", "",
             "from pmagpy import pmag", "from pmagpy import pmagplotlib_interactive as pmagplotlib_i", "",
             code.directory_line(study_directory(s)),
             code.assign("measurements", code.call("pd.read_csv", code.Name('os.path.join(directory, "measurements.txt")'),
                                                   sep="\t", header=1)),
             code.assign("rows", f"measurements[measurements[\"specimen\"] == {code.literal(spec.name)}]")]
    orient = {}
    o = spec.orientation
    if o is not None and o.has_geographic:
        orient = {"azimuth": _number(o.azimuth), "dip": _number(o.dip)}
        if o.has_tilt:
            orient.update(bed_dip_direction=_number(o.bed_dip_direction), bed_dip=_number(o.bed_dip))
        source = "its own row of specimens.txt" if o.source == "specimen" else f"sample {o.sample} in samples.txt"
        codes = ":".join(c for c in o.method_codes if c)
        lines.append(f"# the orientation used: {source}" + (f" ({codes})" if codes else ""))
    else:
        lines.append("# no orientation: specimen coordinates only")
    lines.append(code.assign("steps", code.call("pmag.demag_step_table", code.Name("rows"), spec.intensity_column,
                                                **orient)))
    bad = [int(i) for i in np.flatnonzero(steps["quality"].to_numpy() == "b")]
    lines.append("# the steps' quality as flagged in the analysis (positions in the step table)")
    lines.append('steps["quality"] = "g"')
    if bad:
        lines.append(f'steps.loc[{code.literal(bad)}, "quality"] = "b"')
    lines += ["", code.assign("coord", f"{coord}   # {COORD_COMMENT[coord]}")]
    labels = steps["label"].tolist()
    cur = s.current
    fit_lines = []
    for comp in s.components():
        res = s.data.fit(comp, coord)
        bounds = f"{labels[comp.imin]} – {labels[comp.imax]}"
        if res is None:
            lines.append(f"# {comp.name} ({comp.fit_type}, {bounds}): too few good steps to fit")
            continue
        selected = cur is not None and comp.key() == cur.key()
        extra = {"name": comp.name, "color": s.color_of(comp.name)}
        if selected:
            extra["selected"] = True
        fit = code.call("pmag.fit_demag_steps", code.Name("steps"), comp.imin, comp.imax, comp.fit_type,
                        code.Name("coord"), width=200)
        fit_lines.append(f"    dict({fit}, {', '.join(f'{k}={code.literal(v)}' for k, v in extra.items())}),"
                         f"   # {bounds}" + ("" if comp.quality == "g" else ", flagged bad"))
    if fit_lines:
        lines += ["fits = ["] + fit_lines + ["]"]
    else:
        lines.append("fits = []")
    lines += ["for fit in fits:",
              '    print(fit["name"], fit["fit_type"], round(fit["dir_dec"], 1), round(fit["dir_inc"], 1),',
              '          "MAD", round(fit["dir_mad_free"], 1), "n", fit["dir_n_measurements"])',
              "",
              code.assign("figure", code.call("pmagplotlib_i.plot_zed", code.Name("steps"), code.Name("coord"),
                                               code.Name("fits"), projection=s.projection,
                                               label_every=int(s.label_every), name=spec.name)),
              "show(figure)"]
    return lines


# ---------------------------------------------------------------------------
# The fits of the study, for the means and poles
# ---------------------------------------------------------------------------
FITS_COLUMNS = ["specimen", "sample", "site", "location", "dir_comp", "dir_tilt_correction", "dir_dec", "dir_inc",
                "dir_alpha95", "dir_mad_free", "dir_n_measurements", "method_codes", "result_quality",
                "fails_criteria", "dir_type", "end_dec", "end_inc", "dir_bfv_dec", "dir_bfv_inc", "lat", "lon"]


def fits_table(session, coord: int) -> pd.DataFrame:
    """The session's fits in ``coord`` as the means average them: one row per fit (and per stored
    interpretation the means take as published: of a specimen without measurements, that cannot be refit,
    or whose stored values are chosen over its refit), at full precision, in the session's order, with the specimen's sample, site and
    location, the site's position (``lat``/``lon``), ``dir_type`` ('l' or 'p'), the direction a plane
    mean starts from (``end_dec``/``end_inc``) and whether the fit fails the DE-SPEC criteria."""
    data = session.data
    failing = data.failing_components()
    rows = []
    for res in data._fits_for_means(coord):
        spec = data.specimens[res.specimen]
        end_dec, end_inc = data._end_of(res, coord)
        lat, lon = data.site_coords.get(spec.site, (np.nan, np.nan))
        rows.append({"specimen": res.specimen, "sample": spec.sample, "site": spec.site, "location": spec.location,
                     "dir_comp": res.dir_comp, "dir_tilt_correction": coord, "dir_dec": res.dir_dec,
                     "dir_inc": res.dir_inc, "dir_alpha95": res.dir_alpha95, "dir_mad_free": res.dir_mad_free,
                     "dir_n_measurements": res.dir_n_measurements, "method_codes": res.method_codes,
                     "result_quality": res.result_quality,
                     "fails_criteria": (res.specimen, res.dir_comp) in failing,
                     "dir_type": res.direction_type, "end_dec": end_dec, "end_inc": end_inc, "lat": lat, "lon": lon})
    for r in data._stored_for_means(coord, None, include_bad=True).to_dict("records"):
        lat, lon = data.site_coords.get(r["site"], (np.nan, np.nan))
        rows.append({**{c: r.get(c, np.nan) for c in FITS_COLUMNS if c in r}, "fails_criteria": False,
                     "dir_tilt_correction": coord, "lat": lat, "lon": lon,
                     "result_quality": "" if mp.is_null(r.get("result_quality")) else str(r["result_quality"])})
    return pd.DataFrame(rows, columns=FITS_COLUMNS)


def fits_table_path(session) -> str:
    """Where :func:`write_fits_table` writes: the study's folder under ``<PmagPy folder>/Show code/``
    (``~/PmagPy/Show code/<study>-<fingerprint>/fits.txt``), where the application keeps its own files."""
    study = session.source_directory or session.directory
    return os.path.join(datasets.default_output_dir(study, base=os.path.join(datasets.output_base(), CODE_DIR)),
                        FITS_TABLE)


def write_fits_table(session, coord: int) -> str:
    """Write :func:`fits_table` (a MagIC-style specimens table with the columns above) for a script; returns its path."""
    path = fits_table_path(session)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("tab\tspecimens\n")
        fits_table(session, coord).to_csv(fh, sep="\t", index=False)
    return path


def _fits_preamble(session, coord: int, extra_imports=()) -> list[str]:
    lines = ["import os", "", "import numpy as np", "import pandas as pd", "from bokeh.io import show", "",
             "from pmagpy import pmag", "from pmagpy import pmagplotlib_interactive as pmagplotlib_i", *extra_imports, "",
             code.directory_line(None if runtime.in_browser() else session.directory)]
    if not runtime.in_browser() and session.source_directory and os.path.realpath(session.source_directory) != os.path.realpath(session.directory):
        lines.append(f"# (the working copy of {session.source_directory} that the session's tables are in)")
    where = ('"path/to/fits.txt"   # in the browser edition the table stays in the page' if runtime.in_browser()
             else code.literal(fits_table_path(session)))
    lines += ["# the session's fits at full precision, with each specimen's sample, site, location and site position,",
              "# written by PmagPy Directions when this code was shown (in its own folder, not the study's):",
              f"fits_file = {where}",
              code.assign("fits", code.call("pd.read_csv", code.Name("fits_file"),
                                            sep="\t", header=1,
                                            dtype={c: code.Name("str") for c in ("specimen", "sample", "site", "location", "dir_comp",
                                                                    "result_quality")},
                                            keep_default_na=False, na_values=[""])),
              code.assign("coord", f"{coord}   # {COORD_COMMENT[coord]}"),
              'fits = fits[fits["dir_tilt_correction"] == coord]']
    return lines


def _colors_line(session, names) -> str:
    return code.assign("colors", code.literal({n: session.color_of(n) for n in names}))


def _left_out(session, lower: str, coord: int, comp: Optional[str], site_over: str = "specimens") -> list:
    """(name, component) of the ``lower`` means left out of the level above: failing DE-SAMP/DE-SITE
    and, for sites, not chosen for the component's pole."""
    data = session.data
    pairs = set(data.failing_groups(lower, coord, site_over))
    if lower == "site":
        names = data.mean_group_names("site")
        for c in data.component_names():
            if comp and c != comp:
                continue
            pairs |= {(str(n), c) for n in names if not data.in_pole(n, c)}
    return sorted((str(a), str(b)) for a, b in pairs if comp is None or b == comp)


def means_lines(session, level: str, name: str, comp: Optional[str], over: str, stat: str) -> list[str]:
    """The script of the Means view: the group's mean(s) and the net of what is averaged."""
    s, coord = session, session.coord
    by = [level, "dir_comp"]
    unify, flip = bool(s.unify_polarity), bool(s.flip_polarity)
    lines = _fits_preamble(s, coord, ["from pmagpy import ipmag"] if stat == "bingham" else [])
    comps = [comp] if comp else list(dict.fromkeys(list(s.data.component_names()) + list(
        s.data.stored_only_interpretations()["dir_comp"] if len(s.data.stored_only_interpretations()) else [])))
    lines.append(_colors_line(s, comps))
    if comp:
        lines.append(f'fits = fits[fits["dir_comp"] == {code.literal(comp)}]')
    lines += ["# averaged: the fits not flagged bad that pass the DE-SPEC criteria",
              'averaged = fits[(fits["result_quality"] != "b") & ~fits["fails_criteria"].astype(bool)]']
    vgp_cols = coord != dc.COORD_SPECIMEN
    if over == "specimens":
        if level == "location":
            lines.append('averaged = averaged[averaged["location"].notna()]')
            left = _left_out(s, "site", coord, comp)
            if left:
                lines += ["# sites left out of the location means: failing DE-SITE or not chosen for the pole",
                          code.assign("left_out", code.literal(left)),
                          'averaged = averaged[[(site, c) not in set(map(tuple, left_out)) '
                          'for site, c in zip(averaged["site"], averaged["dir_comp"])]]']
            if unify and vgp_cols:
                lines += ["# each line's VGP, from its site's position: its polarity is that of its VGP",
                          'lines = averaged["dir_type"] != "p"',
                          'averaged.loc[lines, ["vgp_lat", "vgp_lon"]] = '
                          'pmag.mean_vgps(averaged[lines])[["vgp_lat", "vgp_lon"]].to_numpy()']
            lines += ["# the whole study's lines decide the polarity axis of each component",
                      code.assign("means", code.call("pmag.location_means", code.Name("averaged"), by, unify=unify,
                                                     polarity_by=["dir_comp"] if unify else None,
                                                     reference_pole=tuple(float(v) for v in dc.PRESENT_NORTH_POLE),
                                                     flip=flip, n_column="dir_n_specimens")),
                      f"means = means[means[{code.literal(level)}] == {code.literal(name)}]"]
        else:
            lines += [f"averaged = averaged[averaged[{code.literal(level)}] == {code.literal(name)}]",
                      code.assign("means", code.call("pmag.direction_means", code.Name("averaged"), by))]
            pos = s.data.site_coords.get(_site_of(s, level, name))
            if vgp_cols and pos is not None:
                lines += [f"means[\"lat\"], means[\"lon\"] = {code.literal(float(pos[0]))}, {code.literal(float(pos[1]))}"
                          "   # the site's position",
                          "means = pmag.mean_vgps(means)"]
        lines += ["# on the net: the group's fits not flagged bad",
                  f"shown = fits[(fits[{code.literal(level)}] == {code.literal(name)}) & (fits[\"result_quality\"] == \"g\")]",
                  'label = shown["specimen"]']
    else:
        lower = over[:-1]
        site_over = "specimens"
        lower_by = [lower, level, "dir_comp"]
        lines += [f"# the {lower} means the {level} means average",
                  code.assign("lower", code.call("pmag.direction_means", code.Name("averaged"), lower_by)),
                  "# a mean of a single plane is a plane (its dec/inc is the plane's pole)",
                  'lower["dir_type"] = np.where(pmag.lone_plane_means(lower), "p", "l")']
        if vgp_cols and lower in ("site", "sample"):
            lines += ['positions = averaged.groupby(' + code.literal(lower_by) + ', sort=False)[["lat", "lon"]].first()',
                      'lower = lower.join(positions, on=' + code.literal(lower_by) + ')',
                      "lower = pmag.mean_vgps(lower)"]
        lines += [f"# on the net: the {lower} means of {name}",
                  f"shown = lower[lower[{code.literal(level)}] == {code.literal(name)}]",
                  f"label = shown[{code.literal(lower)}]"]
        left = _left_out(s, lower, coord, comp, site_over)
        if left:
            lines += [f"# {lower} means left out: failing their criterion" + (" or not chosen for the pole" if lower == "site" else ""),
                      code.assign("left_out", code.literal(left)),
                      f'lower = lower[[(n, c) not in set(map(tuple, left_out)) for n, c in zip(lower[{code.literal(lower)}], lower["dir_comp"])]]']
        n_col = {"site": "dir_n_samples", "location": "dir_n_sites"}[level]
        if level == "location":
            lines.append(code.assign("means", code.call("pmag.location_means", code.Name("lower"), by, unify=unify,
                                                        polarity_by=["dir_comp"] if unify else None,
                                                        reference_pole=tuple(float(v) for v in dc.PRESENT_NORTH_POLE),
                                                        flip=flip, n_column=n_col)))
        else:
            lines.append(code.assign("means", code.call("pmag.direction_means", code.Name("lower"), by, n_column=n_col)))
            pos = s.data.site_coords.get(str(name))
            if vgp_cols and pos is not None:
                lines += [f"means[\"lat\"], means[\"lon\"] = {code.literal(float(pos[0]))}, {code.literal(float(pos[1]))}"
                          "   # the site's position",
                          "means = pmag.mean_vgps(means)"]
        lines.append(f"means = means[means[{code.literal(level)}] == {code.literal(name)}]")
    lines += ['print(means[[' + ", ".join(code.literal(c) for c in by) + ', "dir_dec", "dir_inc", "dir_alpha95", "dir_k"]])', "",
              "# the net: lines as points, planes as great circles with their best-fit vectors, the means",
              'planes = shown["dir_type"] == "p"',
              'directions = [(d, i, n, c, colors[c]) for d, i, n, c in zip(shown["dir_dec"][~planes], shown["dir_inc"][~planes], '
              'label[~planes], shown["dir_comp"][~planes])]',
              'circles = [(d, i, colors[c]) for d, i, c in zip(shown["dir_dec"][planes], shown["dir_inc"][planes], '
              'shown["dir_comp"][planes])]',
              "vectors = []",
              'for c, group in shown.groupby("dir_comp", sort=False):',
              '    records = [{"dir_dec": d, "dir_inc": i, "dir_type": t} for d, i, t in zip(group["dir_dec"], group["dir_inc"], group["dir_type"])]',
              '    names = label[group.index][(group["dir_type"] == "p").to_numpy()]',
              "    vectors += [(d, i, n, c, colors[c]) for (d, i), n in zip(pmag.plane_best_fit_vectors(records), names)]"]
    lines += _stat_lines(stat)
    title = f"{level} {name} · {comp or 'all'} · {dc.COORD_NAMES[coord]}"
    lines += [code.assign("figure", code.call("pmagplotlib_i.plot_directions", code.Name("directions"), code.Name("circles"),
                                               code.Name("shown_means"), code.Name("vectors"), title=title)),
              "show(figure)"]
    return lines


def _site_of(session, level: str, name: str) -> Optional[str]:
    """The site of a sample or site (the one whose position its VGP is taken at)."""
    if level == "site":
        return str(name)
    for spec in session.data.specimens.values():
        if str(spec.sample) == str(name):
            return spec.site
    return None


def _stat_lines(stat: str) -> list[str]:
    """The means drawn on the net under the statistic chosen."""
    if stat == "fisher":
        return ['shown_means = [(m, colors[m["dir_comp"]]) for m in means.to_dict("records")]']
    lines = ["# the means drawn are of the lines on the net, per component",
             "shown_means = []",
             'for c, group in shown[~planes].groupby("dir_comp", sort=False):',
             '    block = group[["dir_dec", "dir_inc"]].astype(float).values.tolist()']
    if stat == "polarity":
        lines += ["    # one Fisher mean per polarity mode, the modes separated about the principal direction",
                  "    if len(block) == 1:",
                  '        shown_means.append(({"dir_dec": block[0][0], "dir_inc": block[0][1], "dir_comp": c}, colors[c]))',
                  "        continue",
                  "    for mode in sorted(pmag.separate_directions(block), key=len, reverse=True):",
                  "        if len(mode) == 1:",
                  '            shown_means.append(({"dir_dec": mode[0][0], "dir_inc": mode[0][1], "dir_comp": c}, colors[c]))',
                  "        elif len(mode):",
                  "            fm = pmag.fisher_mean([list(d) for d in mode])",
                  '            shown_means.append(({"dir_dec": fm["dec"], "dir_inc": fm["inc"], "dir_alpha95": fm["alpha95"],',
                  '                                 "dir_comp": c}, colors[c]))']
    else:
        lines += ["    # the Bingham mean, by the end of its axis nearer the data",
                  "    if len(block) < 2:",
                  "        continue",
                  "    b = ipmag.bingham_mean(di_block=block)",
                  '    dec, inc = float(b["dec"]), float(b["inc"])',
                  "    if pmag.angle([dec, inc], pmag.polarity_axis(block))[0] > 90:",
                  "        dec, inc = (dec + 180.0) % 360.0, -inc",
                  '    shown_means.append(({"dir_dec": dec, "dir_inc": inc, "dir_comp": c}, colors[c]))']
    return lines


def poles_lines(session, level: str, comp: str, center: tuple, sites: list) -> list[str]:
    """The script of the Poles view: the VGPs of the sites (or samples) in the pole, the mean pole, the globe."""
    s, coord = session, session.coord
    unify, flip = bool(s.unify_polarity), bool(s.flip_polarity)
    lines = _fits_preamble(s, coord, ["from pmagpy import ipmag", "import matplotlib.pyplot as plt"])
    lines += ["# the sampling sites drawn on the globe (lon, lat, site)",
              code.assign("sites", code.literal([(round(float(lon), 6), round(float(lat), 6), str(n)) for lon, lat, n in sites])),
              f'fits = fits[fits["dir_comp"] == {code.literal(comp)}]',
              "# averaged: the fits not flagged bad that pass the DE-SPEC criteria",
              'averaged = fits[(fits["result_quality"] != "b") & ~fits["fails_criteria"].astype(bool)]',
              code.assign("means", code.call("pmag.direction_means", code.Name("averaged"), [level, "dir_comp"])),
              f'positions = averaged.groupby({code.literal([level, "dir_comp"])}, sort=False)[["lat", "lon"]].first()',
              f'means = pmag.mean_vgps(means.join(positions, on={code.literal([level, "dir_comp"])}))']
    left = _left_out(s, level, coord, comp)
    if level == "sample":
        sites_out = {n for n, c in _left_out(s, "site", coord, comp) if c == comp} - \
            {n for n, c in s.data.failing_groups("site", coord) if c == comp}
        left = sorted(set(left) | {(str(spec.sample), comp) for spec in s.data.specimens.values()
                                   if spec.site in sites_out and spec.sample})
    if left:
        lines += [f"# {level}s left out of the pole: failing their criterion or not chosen for it",
                  code.assign("left_out", code.literal(left)),
                  f'means = means[[(n, c) not in set(map(tuple, left_out)) for n, c in zip(means[{code.literal(level)}], means["dir_comp"])]]']
    lines.append('vgps = means.dropna(subset=["vgp_lat", "vgp_lon"])')
    if unify:
        lines += ["# brought to a common polarity about the principal axis of the VGPs, pointed at the north pole",
                  code.assign(["vgps", "flipped"], code.call("pmag.common_polarity", code.Name("vgps"),
                                                             reference_pole=tuple(float(v) for v in dc.PRESENT_NORTH_POLE),
                                                             flip=flip))]
    elif flip:
        lines += ["# the antipodes reported (the other polarity)",
                  "flipped = np.ones(len(vgps), dtype=bool)",
                  'vgps[["vgp_lon", "vgp_lat"]] = [list(pmag.antipode(lon, lat)) for lon, lat in zip(vgps["vgp_lon"], vgps["vgp_lat"])]']
    else:
        lines.append("flipped = np.zeros(len(vgps), dtype=bool)")
    lines += ["pole = None",
              "if len(vgps) > 1:",
              '    fm = pmag.fisher_mean(vgps[["vgp_lon", "vgp_lat"]].astype(float).values.tolist())',
              '    pole = {"plon": float(fm["dec"]), "plat": float(fm["inc"]), "A95": float(fm["alpha95"]), "K": float(fm["k"]),',
              '            "N": int(fm["n"]), "reversed_perc": 100.0 * float(np.mean(flipped))}',
              '    site_lat, site_lon = pmag.mean_position(vgps["lat"], vgps["lon"])',
              '    pole["paleolat"] = pmag.lat_from_pole(site_lon, site_lat, pole["plon"], pole["plat"])',
              "    print(pole)",
              "",
              f"center = {code.literal(tuple(round(float(v), 6) for v in center))}   # the globe's center (lon, lat)",
              "# the globe of the Poles view, drawn with cartopy: land, ocean and a 30 degree graticule",
              code.assign("map_axis", code.call("ipmag.make_orthographic_map", central_longitude=code.Name("center[0]"),
                                                 central_latitude=code.Name("center[1]"), figsize=(6, 6),
                                                 land_color=LAND_COLOR, land_edge_color=LAND_EDGE, add_ocean=True,
                                                 ocean_color=OCEAN_COLOR, lat_grid=[-60.0, -30.0, 0.0, 30.0, 60.0],
                                                 lon_grid=[float(v) for v in range(-180, 181, 30)])),
              "# the VGPs: filled as computed, open where the antipode is used",
              f"color = {code.literal(s.color_of(comp))}",
              'ipmag.plot_vgp(map_axis, vgp_lon=vgps.loc[~flipped, "vgp_lon"].tolist(), vgp_lat=vgps.loc[~flipped, "vgp_lat"].tolist(),',
              '               color=color, edge=color, markersize=30)',
              'ipmag.plot_vgp(map_axis, vgp_lon=vgps.loc[flipped, "vgp_lon"].tolist(), vgp_lat=vgps.loc[flipped, "vgp_lat"].tolist(),',
              '               color="white", edge=color, markersize=30)',
              "if sites:",
              f"    ipmag.plot_vgp(map_axis, vgp_lon=[s[0] for s in sites], vgp_lat=[s[1] for s in sites], color={code.literal(SITE_COLOR)},",
              f"                   edge={code.literal(SITE_COLOR)}, marker='*', markersize=120)",
              "if pole is not None:",
              f'    ipmag.plot_pole(map_axis, pole["plon"], pole["plat"], pole["A95"], color={code.literal(MEAN_COLOR)},',
              f"                    edgecolor={code.literal(MEAN_COLOR)}, marker='s', markersize=80)",
              "plt.show()"]
    return lines
