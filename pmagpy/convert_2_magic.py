#!/usr/bin/env/pythonw

import copy
import datetime
import io
import json
from functools import reduce
import math
import os
import re
import sys
import pytz
import numpy as np
import pandas as pd
import pmagpy.pmag as pmag
import pmagpy.contribution_builder as cb
from pmagpy import pint_measurements as pim


### shared by the converters

def _fill_required_codes(SpecRecs, SampRecs, MeasRecs, citations="This study"):
    """
    Fill the method codes and citations that MagIC requires in the specimens
    and samples tables (data model 3 records):

    - a specimen without method codes gets the lab protocols (LP-) of its
      measurements; LP-NO is left out when the specimen has another protocol.
      When they have none (a single step), it is LP-DIR-AF or LP-DIR-T for a
      demagnetization step and LP-NO (no demagnetization) for an NRM
    - a sample keeps its sampling, orientation and other codes, loses any lab
      protocol code (the converters' meth_code default is LP-NO, which says
      how the specimens were measured, not how the sample was taken), and gets
      SO-NO (unknown orientation method) if no code is left
    - a record without citations gets the given citation

    Args:
        SpecRecs (list): specimen records (dicts), changed in place
        SampRecs (list): sample records (dicts), changed in place
        MeasRecs (list): measurement records (dicts), after pmag.measurements_methods3
            where the converter uses it
        citations (str): citation for records without one, default "This study"
    """
    protocols, single_steps = {}, {}
    for rec in MeasRecs:
        codes = protocols.setdefault(rec.get('specimen'), [])
        for code in _text(rec.get('method_codes')).split(':'):
            code = code.strip()
            if code.startswith('LP-') and code not in codes:
                codes.append(code)
            if code in ('LT-AF-Z', 'LT-T-Z'):
                single_steps[rec.get('specimen')] = {'LT-AF-Z': 'LP-DIR-AF', 'LT-T-Z': 'LP-DIR-T'}[code]
    for rec in SpecRecs:
        if not _text(rec.get('method_codes')):
            codes = protocols.get(rec.get('specimen'), [])
            if len(codes) > 1:
                codes = [code for code in codes if code != 'LP-NO']
            rec['method_codes'] = ':'.join(codes) or single_steps.get(rec.get('specimen'), 'LP-NO')
    for rec in SampRecs:
        codes = [c.strip() for c in _text(rec.get('method_codes')).split(':')
                 if c.strip() and not c.strip().startswith('LP-')]
        rec['method_codes'] = ':'.join(codes) if codes else 'SO-NO'
    for rec in SpecRecs + SampRecs:
        if not _text(rec.get('citations')):
            rec['citations'] = citations or "This study"


def _text(value):
    """The stripped text of a table value, '' for None or NaN."""
    if value is None or (isinstance(value, float) and np.isnan(value)):
        return ''
    return str(value).strip()


def _fill_required_codes_in_contribution(con, citations="This study"):
    """
    _fill_required_codes for the specimens and samples tables of a
    Contribution, for the converters that make those tables with
    propagate_measurement_info or propagate_all_tables_info. The Contribution
    also holds the records that were already in the output folder, so only
    the specimens measured and the samples without method codes are changed.

    Args:
        con (contribution_builder.Contribution): changed in place
        citations (str): citation for records without one, default "This study"
    """
    meas = con.tables['measurements'].df.to_dict('records') if 'measurements' in con.tables else []
    recs = {dtype: con.tables[dtype].df.to_dict('records') for dtype in ('specimens', 'samples')
            if dtype in con.tables}
    measured = set(rec.get('specimen') for rec in meas)
    _fill_required_codes([rec for rec in recs.get('specimens', []) if rec.get('specimen') in measured],
                         [rec for rec in recs.get('samples', []) if not _text(rec.get('method_codes'))],
                         meas, citations)
    for dtype, records in recs.items():
        df = con.tables[dtype].df
        for column in ('method_codes', 'citations'):
            df[column] = [rec.get(column, '') for rec in records]


### _2g_bin_magic conversion

_2G_BIN_DATE = re.compile(r'[A-Z][a-z]{2} [ 0-9][0-9] [0-9]{4}')
# a step record: its number (one to three digits), a NUL (or a space), then 0xCD
_2G_BIN_STEP = re.compile('(?<=[0-9])[\x00 ]\xcd[\x00 ]')
# a header record: after a 0x02 separator, "0", a byte that is 0x84 in nearly all files, and
# the specimen name from byte 5; the record is 137 bytes long
_2G_BIN_HEADER = re.compile('\x02(?=[\x00 ]0[\x00 ][\x80-\x8f][\x00\x01 ])')


class _TwoGBinHeaderError(ValueError):
    """a 2G binary header whose fields are not where they are in other 2G files"""


def _lab_field_unknown(value):
    """True for a lab-field direction left to be inferred: written as nan, or blank."""
    return str(value).strip().lower() in ('nan', '')


def _lab_field_direction_from_ptrms(ptrms, tolerance=15.):
    """
    The direction of a lab field from the pTRMs it gave
    (pmagpy.pint_measurements.lab_field_from_ptrms, which PmagPy Intensity
    uses to compare a recorded direction with the pTRMs).
    """
    return pim.lab_field_from_ptrms(ptrms, tolerance)


def _lab_field_ptrms(records):
    """
    The pTRMs of the in-field steps of each specimen whose lab-field direction
    is not known (treat_dc_field_phi or _theta nan or blank).

    An in-field step (LT-T-I or LT-AF-I) gives the pTRM gained at its step: the
    difference from the zero-field step (LT-T-Z or LT-AF-Z) of the specimen at
    the same temperature and AC field nearest to it in the file, or, for a step
    with an antiparallel step at the same treatment (Thellier-Thellier; the
    second flagged by _lab_field_sense -1), half their difference.

    Returns
    -------
    dict of specimen: list of cartesian pTRM vectors, along the field of the
    steps with _lab_field_sense 1 (the default)
    """
    def codes(rec):
        return str(rec.get('method_codes', '')).replace(' ', '').split(':')

    def step(rec):
        try:
            return (round(float(rec.get('treat_temp') or 273.), 1),
                    round(float(rec.get('treat_ac_field') or 0.) * 1e4, 1))
        except ValueError:
            return None

    def vector(rec):
        for key in ('magn_moment', 'magn_volume', 'magn_mass'):
            try:
                moment = float(rec.get(key, ''))
                return np.array(pmag.dir2cart([float(rec['dir_dec']), float(rec['dir_inc']), moment]))
            except (KeyError, TypeError, ValueError):
                continue
        return None

    by_specimen = {}
    for index, rec in enumerate(records):
        by_specimen.setdefault(rec.get('specimen', ''), []).append((index, rec))
    ptrms = {}
    for specimen, recs in by_specimen.items():
        zero = {}
        infield = []
        for index, rec in recs:
            key = step(rec)
            if key is None:
                continue
            these = codes(rec)
            if 'LT-T-Z' in these or 'LT-AF-Z' in these:
                zero.setdefault(key, []).append((index, rec))
            elif ('LT-T-I' in these or 'LT-AF-I' in these) and (
                    _lab_field_unknown(rec.get('treat_dc_field_phi', '')) or
                    _lab_field_unknown(rec.get('treat_dc_field_theta', ''))):
                infield.append((index, rec, key))
        used = set()
        for index, rec, key in infield:
            if index in used:
                continue
            sense = rec.get('_lab_field_sense', 1)
            this = vector(rec)
            if this is None:
                continue
            partner = [(i, r) for i, r, k in infield if k == key and i not in used and i != index and
                       r.get('_lab_field_sense', 1) == -sense]
            if partner:
                other = vector(partner[0][1])
                if other is not None:
                    used.update((index, partner[0][0]))
                    ptrms.setdefault(specimen, []).append(sense * (this - other) / 2.)
                    continue
            if key in zero:
                z_index, z_rec = min(zero[key], key=lambda pair: abs(pair[0] - index))
                other = vector(z_rec)
                if other is not None:
                    used.add(index)
                    ptrms.setdefault(specimen, []).append(sense * (this - other))
    return ptrms


def _fill_lab_field_direction(records, label, fallback=None, fmt='%7.1f', tolerance=15.):
    """
    Infer the direction of the lab field, which the user did not give and the
    format does not record, from the measurements, and write it to the
    records whose direction is unknown (nan or blank in treat_dc_field_phi
    and _theta).

    The pTRMs of each specimen (_lab_field_ptrms) give its mean direction
    (_lab_field_direction_from_ptrms). The specimens agree when the mean of
    their directions is within tolerance of an axis that is the nearest axis
    of every specimen (a specimen deflected further by anisotropy or
    alteration still points to it), or, off the axes, when every specimen is
    within tolerance of that mean. The field of the whole file is then that
    axis or mean, also for specimens without pTRMs. Otherwise each specimen
    takes its own (its nearest axis within tolerance, or else its mean). The
    inferred direction, the number of steps it rests on and their spread are
    printed as a warning.

    Parameters
    ----------
    records : list of dict
        measurement records, changed in place; an antiparallel step of a
        Thellier-Thellier pair is flagged with _lab_field_sense -1 (the key is
        removed)
    label : str
        name of the file or converter, for the messages
    fallback : (phi, theta), '' or None
        written to the steps of specimens whose direction cannot be inferred:
        a direction, '' for blank, or None to stop the conversion
    fmt : str
        format of phi and theta in the records

    Returns
    -------
    ok : bool
        False when the direction is needed and cannot be inferred, with
        fallback None
    message : str
    """
    unknown = [rec for rec in records if _lab_field_unknown(rec.get('treat_dc_field_phi', 'x')) or
               _lab_field_unknown(rec.get('treat_dc_field_theta', 'x'))]
    infield_codes = ('LT-T-I', 'LT-AF-I', 'LT-PTRM-I', 'LT-IRM', 'LT-M-I')

    def needs(rec):
        these = str(rec.get('method_codes', '')).replace(' ', '').split(':')
        return any(code in these for code in infield_codes)

    def write(rec, direction):
        sense = rec.pop('_lab_field_sense', 1)
        if direction == '':
            rec['treat_dc_field_phi'], rec['treat_dc_field_theta'] = '', ''
            return
        phi, theta = direction
        if sense == -1:
            phi, theta = (0. if abs(theta) == 90. else (phi + 180.) % 360.), -theta
        rec['treat_dc_field_phi'], rec['treat_dc_field_theta'] = fmt % phi, fmt % theta

    if not any(needs(rec) for rec in unknown):
        # no step in a lab field: the direction is not used
        for rec in unknown:
            write(rec, (0., 0.))
        return True, ''
    ptrms = _lab_field_ptrms(records)
    found = {specimen: _lab_field_direction_from_ptrms(vectors, tolerance) for specimen, vectors in ptrms.items()}
    found = {specimen: result for specimen, result in found.items() if result is not None}
    specimens = sorted({rec.get('specimen', '') for rec in unknown if needs(rec)})
    directions = {}

    def describe(result):
        where = result['axis'] or 'off the coordinate axes, the mean pTRM itself'
        return '{} (phi {:g}, theta {:g})'.format(where, round(result['direction'][0], 1),
                                                   round(result['direction'][1], 1))

    def spread(results):
        angles = np.concatenate([result['angles'] for result in results])
        return 'the steps a median {:.1f} degrees from the mean of their specimen, 90% within {:.1f}'.format(
            float(np.median(angles)), float(np.percentile(angles, 90)))

    def off(result, direction):
        axis = pmag.dir2cart([direction[0], direction[1], 1.])
        return float(np.degrees(np.arccos(np.clip(np.dot(result['vector'], axis), -1, 1))))

    messages = []
    if found:
        study = _lab_field_direction_from_ptrms([result['vector'] for result in found.values()], tolerance)
        if study['axis']:
            agree = all(_lab_field_direction_from_ptrms([result['vector']], 90.)['axis'] == study['axis']
                        for result in found.values())
        else:
            agree = all(off(result, study['direction']) <= tolerance for result in found.values())
        if agree:
            directions = {specimen: study['direction'] for specimen in specimens}
            offsets = {specimen: off(result, study['direction']) for specimen, result in found.items()}
            far = sorted(specimen for specimen, angle in offsets.items() if angle > tolerance)
            message = ('the direction of the lab field was not given; it is taken from the data as {}: the pTRMs '
                       'of {} steps of {} specimen(s), the mean of each specimen within {:.1f} degrees of it (a '
                       'median {:.1f}), {}'.format(describe(study), sum(result['n'] for result in found.values()),
                                                   len(found), max(offsets.values()),
                                                   float(np.median(list(offsets.values()))),
                                                   spread(found.values())))
            if far:
                message += ('; the pTRMs of {} specimen(s) are more than {:g} degrees from it (anisotropy or '
                            'alteration?): {}'.format(len(far), tolerance, ', '.join(
                                '{} {:.1f}'.format(specimen, offsets[specimen]) for specimen in far[:5])) +
                            (', ...' if len(far) > 5 else ''))
            messages.append(message)
        else:
            directions = {specimen: found[specimen]['direction'] for specimen in specimens if specimen in found}
            counts = {}
            for specimen in directions:
                name = describe(found[specimen]) if found[specimen]['axis'] else 'off the axes'
                counts[name] = counts.get(name, 0) + 1
            messages.append('the direction of the lab field was not given, and the pTRMs of the specimens do not '
                            'point to one direction: each specimen takes its own, from the pTRMs of {} steps of {} '
                            'specimen(s) ({}), {}: {}'.format(
                                sum(result['n'] for result in found.values()), len(found),
                                ', '.join('{} {}'.format(count, name) for name, count in
                                          sorted(counts.items(), key=lambda item: -item[1])),
                                spread(found.values()),
                                '; '.join('{} {} from {} steps, their mean {:.1f} degrees from it'.format(
                                    specimen, describe(found[specimen]), found[specimen]['n'],
                                    found[specimen]['offset'])
                                          for specimen in [x for x in specimens if x in found][:10]) +
                                ('; ...' if len(directions) > 10 else '')))
    missing = [specimen for specimen in specimens if specimen not in directions]
    if missing:
        names = ', '.join(missing[:5]) + (', ...' if len(missing) > 5 else '')
        if fallback is None:
            message = ('the direction of the lab field in specimen coordinates is not given and cannot be '
                       'inferred from the data of {} specimen(s) ({}: no in-field step has a zero-field step '
                       'at the same treatment); give it, e.g. 0, -90 for a field along -z'.format(len(missing), names))
            print('-E- {}: {}'.format(label, message))
            return False, message
        if fallback == '':
            messages.append('the direction of the lab field of {} specimen(s) ({}) cannot be inferred from the data '
                            '(no in-field step has a zero-field step at the same treatment) and is left '
                            'blank'.format(len(missing), names))
        else:
            messages.append('the direction of the lab field of {} specimen(s) ({}) cannot be inferred from the data '
                            '(no in-field step has a zero-field step at the same treatment): phi {:g}, theta {:g} '
                            'is written'.format(len(missing), names, fallback[0], fallback[1]))
        for specimen in missing:
            directions[specimen] = fallback
    for rec in unknown:
        write(rec, directions.get(rec.get('specimen', ''), (0., 0.) if not needs(rec) else fallback or ''))
    for message in messages:
        print('-W- {}: {}'.format(label, message))
    return True, '; '.join(messages)


def _2g_bin_read(mag_file_path):
    """
    Read a 2G binary (.dat) file.

    The header and each measurement step are records whose fields are strings
    at fixed offsets, each ending at a NUL (bytes after it can be left over
    from an earlier value); some files have spaces in place of the NULs.
    The header record is 137 bytes long, with the date at byte 27. Some
    versions of the software write one of 141 bytes, in which the volume and
    the declination correction have two more bytes each, so that the date is
    at byte 29 (e.g. the files of https://doi.org/10.5281/zenodo.10914408).
    A header whose date is elsewhere is not read: its fields cannot be placed
    with confidence, so a _TwoGBinHeaderError is raised. A step record
    is found by its number followed by a 0xCD byte, outside the header
    records. A file can hold more than one header record: when measurements
    were added in another session, or when the first holds only the name and
    the full header is repeated after the steps. The header returned is the
    first complete one (with a date).

    Returns
    -------
    header : dict of str (name, volume, azimuth, dip, bed_dip_direction,
        bed_dip, overturned, fold_azimuth, fold_plunge, dec_corr, date) from
        the first complete header, with 'headers', the list of all headers in the file
    steps : list of dict of str, one per step: treatment label, directions in
        specimen, geographic and tilt-corrected coordinates, moment (emu),
        moment/volume (emu/cc), the x, y and z components and their standard
        deviations (emu), the number of readings, and 'session', the index of
        the header the step follows
    """
    with open(mag_file_path, 'rb') as f:
        data = f.read().decode('latin-1')

    def text(rec, start, end):
        """a text field: up to its first NUL, without surrounding spaces"""
        return rec[start:end].split('\x00')[0].strip()

    def token(rec, start, end):
        """a number or code field: its first word, up to the first NUL"""
        words = rec[start:end].split('\x00')[0].split()
        return words[0] if words else ''

    headers = []
    for match in _2G_BIN_HEADER.finditer(data):
        start = match.end()
        head, end = data[start:start + 137], start + 137
        volume, dec_corr = token(head, 14, 19), token(head, 132, 137)
        date = _2G_BIN_DATE.match(head, 27)
        if date is None and _2G_BIN_DATE.match(head, 29):
            record, end = data[start:start + 141], start + 141
            volume, dec_corr = token(record, 14, 21), token(record, 134, 141)
            head = record[:19] + record[21:139]
            date = _2G_BIN_DATE.match(head, 27)
        if date is None and _2G_BIN_DATE.search(head[:60]):
            # a date, but not where other 2G files have it: the other fields are not
            # where they are expected either (a header without a date is read as usual)
            raise _TwoGBinHeaderError(
                'the header of this file is not laid out as in other 2G binary files (its date is not '
                'at byte 27 or 29), so its volume and orientation cannot be read with confidence; please '
                'report the file to PmagPy')
        headers.append({'name': text(head, 5, 14), 'volume': volume,
                        'azimuth': token(head, 101, 106),
                        'dip': token(head, 106, 110),
                        'bed_dip_direction': token(head, 110, 115),
                        'bed_dip': token(head, 115, 119),
                        'overturned': head[119:120] == '\x01',
                        'fold_azimuth': token(head, 120, 128),
                        'fold_plunge': token(head, 128, 132),
                        'dec_corr': dec_corr,
                        'date': date.group(0) if date else '',
                        'start': start, 'end': end})
    if not headers:
        raise ValueError('not a 2G binary file: no header record')
    offsets = {'dec': (13, 19), 'inc': (19, 25),
               'geo_dec': (25, 31), 'geo_inc': (31, 37),
               'tilt_dec': (37, 43), 'tilt_inc': (43, 49),
               'moment': (49, 59), 'moment_volume': (59, 69),
               'x': (69, 80), 'x_sigma': (80, 90), 'n': (90, 93),
               'y': (101, 112), 'y_sigma': (112, 122),
               'z': (133, 144), 'z_sigma': (144, 154)}
    steps = []
    for match in _2G_BIN_STEP.finditer(data):
        marker = match.start() + 1
        if any(h['start'] <= marker < h['end'] for h in headers):
            continue
        rec = data[marker - 3:marker - 3 + 154]
        step = {'treatment': token(rec, 5, 13)}
        step.update({key: token(rec, a, b) for key, (a, b) in offsets.items()})
        if step['dec'] == '':
            continue  # an interrupted record; the step is repeated later
        step['session'] = sum(1 for h in headers if h['start'] < marker) - 1
        steps.append(step)
    # the header read is the first complete one (with a date): some files begin with a header
    # record that holds only the name, and repeat the full header after the steps
    header = dict(next((h for h in headers if h['date']), headers[0]), headers=headers)
    return header, steps


def _2g_bin_treatment(label, experiment):
    """
    The treatment of a 2G step label: (kind, value, code), with kind 'NRM',
    'AF' (value in mT) or 'T' (value in degrees C), or None for a label
    without a value. For experiments other than Demag, the decimal part of
    the label is the step code (e.g. 450.1 is code 1 at 450), as in
    convert_2_magic.generic.
    """
    label = label.strip()
    if label.upper() == 'NRM':
        return 'NRM', 0., 0
    match = re.match(r'([0-9]+)(?:\.([0-9]+))?\s*(mT|MT|C)?$', label)
    if match is None:
        return None
    number, decimals, unit = match.groups()
    if unit in ('mT', 'MT'):
        kind = 'AF'
    elif unit == 'C':
        kind = 'T'
    else:  # a number without a unit: thermal, but alternating field in an AARM experiment
        kind = 'AF' if 'AARM' in experiment else 'T'
    if experiment == 'Demag':
        value, code = float(number + ('.' + decimals if decimals else '')), 0
    else:
        value, code = float(number), int(decimals) if decimals else 0
    if value == 0:
        return 'NRM', 0., code
    return kind, value, code


def _2g_bin(dir_path=".", mag_file="", dec_corr=True,meas_file='measurements.txt',
            spec_file="specimens.txt", samp_file="samples.txt", site_file="sites.txt",
            loc_file="locations.txt", or_con='5', specnum=0, samp_con='2', corr='1',specname=False,
            gmeths="FS-FD:SO-POM", location="unknown", inst="", user="", noave=True, input_dir="",
            savelast=False,lat="", lon="",labfield=0, labfield_phi=None, labfield_theta=None,
            experiment="Demag", cooling_times_list=[]):

    """
    Convert 2G binary format file to MagIC file(s)

    The header fields are read at their fixed positions. The stored sample
    orientation is converted with or_con (the 2G software stores the plunge
    of the core axis + 90, convention 5); the declination correction stored
    in the file is added to the azimuth and to the bedding dip direction; an
    overturned bed (flagged in the file) is written with dip direction + 180
    and dip 180 - dip. With these, the samples table reproduces the
    geographic and tilt-corrected directions stored with every step. A
    header field that is empty is left empty (an orientation is not taken
    as 0), and a fold axis in the header is reported but not applied. A
    file with more than one header (measurements added in another session)
    is converted with the orientation of the first, with a warning. The
    specimen name is the one in the file, as written; the 2G software keeps
    8 characters, so a warning suggests specname=True when the name in the
    file is the start of the file name. Steps whose label has no treatment
    value are left out, with a warning. magn_volume is the moment divided by
    the volume of the header, with a warning when the moment per volume
    stored with a step was computed with another volume.

    Parameters
    ----------
    dir_path : str
        output directory, default "."
    mag_file : str
        input file name
    dec_corr : bool
        if True (default), add the declination correction stored in the file
        to the azimuth and bedding dip direction
    meas_file : str
        output measurement file name, default "measurements.txt"
    spec_file : str
        output specimen file name, default "specimens.txt"
    samp_file: str
        output sample file name, default "samples.txt"
    site_file : str
        output site file name, default "sites.txt"
    loc_file : str
        output location file name, default "locations.txt"
    or_con : number
        orientation convention, default '5' (the convention of the 2G
        software), see info below
    specnum : int
        number of characters to designate a specimen, default 0
    specname : bool
        if True, use file name stem for specimen name, if False, read from within file, default = False
    samp_con : str
        (specimen/)sample/site naming convention, default '2', see info below
    corr: str
        not used
    gmeths : str
        sampling method codes, default "FS-FD:SO-POM", see info below
    location : str
        location name, default "unknown"
    inst : str
        instrument, default ""
    user : str
        user name, default ""
    noave : bool
       do not average replicate measurements, default True (every measurement is kept)
    savelast : bool
       take the last measurement if replicates at treatment step, default is False
    input_dir : str
        input file directory IF different from dir_path, default ""
    lat : float
        latitude, default ""
    lon : float
        longitude, default ""
    labfield : float
        dc lab field in microtesla, for the in-field steps of PI, ATRM,
        AARM and CR experiments
    labfield_phi : float
        declination of the lab field in specimen coordinates, 0-360
        (PI and CR; anisotropy positions give their own). The format does
        not record it: when not given it is inferred from the data (the
        mean direction of the pTRMs gained at the in-field steps, the
        nearest coordinate axis when within 15 degrees of it), with a
        warning, and a PI or CR file whose pTRMs cannot be found is not
        converted
    labfield_theta : float
        inclination of the lab field in specimen coordinates, -90 - 90
    experiment : str
        experiment type, see info below;  default is Demag
    cooling_times_list : list
        cooling rates in K/minute (a list, or a string separated by
        commas), in the order of the steps XXX.1, XXX.2, ... (or XXX.10,
        XXX.20, ...); the last is used for the alteration check XXX.7

    Returns
    ---------
    Tuple : (True or False indicating if conversion was successful, path of
        the measurements file written, or an error message)


    Info
    ----------
    Orientation convention:
        [1] Lab arrow azimuth= mag_azimuth; Lab arrow dip=-field_dip
            i.e., field_dip is degrees from vertical down - the hade
        [2] Lab arrow azimuth = mag_azimuth-90; Lab arrow dip = -field_dip
            i.e., mag_azimuth is strike and field_dip is hade
        [3] Lab arrow azimuth = mag_azimuth; Lab arrow dip = 90-field_dip
            i.e.,  lab arrow same as field arrow, but field_dip was a hade.
        [4] lab azimuth and dip are same as mag_azimuth, field_dip
        [5] lab azimuth is same as mag_azimuth,lab arrow dip=field_dip-90 [default]
        [6] Lab arrow azimuth = mag_azimuth-90; Lab arrow dip = 90-field_dip
        [7] all others you will have to either customize your
            self or e-mail ltauxe@ucsd.edu for help.

   Sample naming convention:
        [1] XXXXY: where XXXX is an arbitrary length site designation and Y
            is the single character sample designation.  e.g., TG001a is the
            first sample from site TG001.
        [2] XXXX-YY: YY sample from site XXXX (XXX, YY of arbitrary length) [default]
        [3] XXXX.YY: YY sample from site XXXX (XXX, YY of arbitrary length)
        [4-Z] XXXX[YYY]:  YYY is sample designation with Z characters from site XXX
        [5] site name = sample name
        [6] site name entered in site_name column in the orient.txt format input file  -- NOT CURRENTLY SUPPORTED
        [7-Z] [XXX]YYY:  XXX is site designation with Z characters from samples  XXXYYY
       [8] siteName_sample_specimen: the three are differentiated with '_'

    Sampling method codes:
         FS-FD field sampling done with a drill
         FS-H field sampling done with hand samples
         FS-LOC-GPS  field location done with GPS
         FS-LOC-MAP  field location done with map
         SO-POM   a Pomeroy orientation device was used
         SO-ASC   an ASC orientation device was used
         SO-MAG   orientation with magnetic compass
         SO-SUN   orientation with sun compass

    Experiment type and step labels:
        The 2G software labels a step NRM, with a temperature (350C), or with
        an alternating field (20mT); a number without a unit is a
        temperature, or a field in an AARM experiment.
        Demag:
            AF and/or thermal demagnetization; a decimal is part of the value
            (2.5mT is 2.5 mT)
        PI:
            thermal paleointensity (ZI/IZ/IZZI). The decimal is the step code:
            XXX.0 zero field, XXX.1 in field, XXX.2 pTRM check, XXX.3 tail
            check, XXX.4 additivity check (XXX.10, XXX.20 ... also work)
        ATRM 6, AARM 6:
            anisotropy of TRM (thermal) or ARM (alternating field) in 6
            positions: XXX.0 baseline in zero field, XXX.1 to XXX.6 the lab
            field along +x, +y, +z, -x, -y, -z, and for ATRM XXX.7 the
            alteration check (along +x). For AARM a baseline precedes each
            in-field step (80.0, 80.1, 80.0, 80.2, ...), as ipmag.aarm_magic
            and thellier_gui pair them; a warning is printed otherwise
        CR:
            cooling rate experiment: XXX.0 baseline in zero field (optional),
            XXX.1, XXX.2 ... in field with the cooling rates of
            cooling_times_list in that order, XXX.7 the alteration check
        NLT (non-linear TRM) is not supported.
        Replicate steps (the same label one after another) are all kept by
        default (noave=True); with noave=False they are averaged (DE-VM), and
        with savelast the last is kept.
        Each step also stores its direction in geographic coordinates. A step
        whose stored direction is more than 1 degree from the one given by the
        header orientation, while most steps of the specimen agree with it, was
        probably remeasured and rejected: it is written with quality b and a
        note, and is not averaged with its replicates. When most steps disagree,
        the orientation itself is in doubt and a warning is printed.



    """

    # format and fix variables
    specnum = -int(specnum)
    input_dir_path, dir_path = pmag.fix_directories(input_dir, dir_path)
    output_dir_path = dir_path
    samp_con, Z, message = pmag.parse_samp_con(samp_con if samp_con else '2')
    if message:
        print(message)
        return False, message
    if samp_con == '6':
        print('Naming convention option [6] not currently supported')
        return False, 'Naming convention option [6] not currently supported'
    experiment = str(experiment or 'Demag').strip()
    n_positions = 6
    if experiment.split()[0] in ('ATRM', 'AARM'):
        if len(experiment.split()) > 1:
            n_positions = int(experiment.split()[1])
        experiment = experiment.split()[0]
        if n_positions != 6:
            message = '{} in {} positions is not supported (6 positions only)'.format(experiment, n_positions)
            print(message)
            return False, message
    if experiment not in ('Demag', 'PI', 'ATRM', 'AARM', 'CR'):
        message = 'experiment {} is not supported (Demag, PI, ATRM 6, AARM 6 or CR)'.format(experiment)
        print(message)
        return False, message
    if experiment == 'CR':
        if isinstance(cooling_times_list, str):
            cooling_times_list = cooling_times_list.split(',')
        cooling_times_list = [str(x).strip() for x in cooling_times_list if str(x).strip()]
        if not cooling_times_list:
            print('the CR experiment needs cooling_times_list')
            return False, 'the CR experiment needs cooling_times_list'
    # the 2G binary format does not record the direction of the lab field: when it is not given,
    # it is written as nan and inferred from the data
    infer_direction = labfield_phi in (None, "") or labfield_theta in (None, "")
    if infer_direction:
        labfield_phi, labfield_theta = np.nan, np.nan
    if not mag_file:
        print("mag file is required input")
        return False, "mag file is required input"
    mag_file_path = pmag.resolve_file_name(mag_file, input_dir_path)

    # samples already in the samples file of the output directory are kept (the sample of
    # this file replaces its earlier row)
    try:
        SampRecs, file_type = pmag.magic_read(os.path.join(output_dir_path, samp_file))
        if file_type != 'samples':
            SampRecs = []
    except Exception:
        SampRecs = []
    SpecRecs, SiteRecs, LocRecs = [], [], []
    try:
        header, steps = _2g_bin_read(mag_file_path)
    except _TwoGBinHeaderError as ex:
        message = '{}: {}'.format(mag_file, ex)
        print(message)
        return False, message
    except Exception as ex:
        print('ex', ex)
        print("bad mag file")
        return False, "bad mag file"
    if not steps:
        print("no measurements in", mag_file)
        return False, "no measurements in " + mag_file

    # specimen name
    spec = header['name']
    stem = os.path.splitext(os.path.basename(mag_file))[0]
    if specname:
        specname = stem
    elif not spec:
        print('-W- {}: the file gives no specimen name; the file name is used'.format(mag_file))
        specname = stem
    else:
        specname = spec
        # the 2G software keeps 8 characters of a name, so longer names are cut, and
        # specimens whose names differ only after the 8th character share a name
        if len(stem) > len(spec) and stem.upper().startswith(spec.upper()):
            print('-W- {}: the specimen name in the file, {}, is the start of the file name; '
                  'use specname=True to name the specimen after the file'.format(mag_file, spec))
    print('importing ', specname)

    # a file with more than one header holds measurements of more than one session
    if len(header['headers']) > 1:
        described = ['{} {}'.format(h['date'] or 'no date',
                                    '/'.join([h['azimuth'], h['dip']]) if h['azimuth'] and h['dip']
                                    else 'no orientation') for h in header['headers']]
        print('-W- {}: the file holds {} headers (measurement sessions, or a header repeated): {}. '
              'The orientation of the first complete header (with a date) is used for all steps; '
              'check the steps after the first session.'.format(
                  mag_file, len(described), '; '.join(described)))

    # orientation and bedding, from the first header. Empty fields are missing values,
    # not 0; the declination correction stored in the file is added to the azimuth and
    # the bedding dip direction
    def number(key):
        value = header[key]
        if value == '':
            return None
        try:
            return float(value)
        except ValueError:
            print('-W- {}: the {} field of the header, {}, is not a number'.format(mag_file, key, value))
            return None
    vol_cc = number('volume')
    vol = vol_cc * 1e-6 if vol_cc else None  # m^3 from cc
    deccorr = (number('dec_corr') or 0.) if dec_corr else 0.
    az, pl = number('azimuth'), number('dip')
    bed_dip_dir, bed_dip = number('bed_dip_direction'), number('bed_dip')
    if az is None or pl is None:
        print('-W- {}: the header gives no sample orientation; azimuth and dip are left '
              'empty'.format(mag_file))
    else:
        az = (az + deccorr) % 360
    if bed_dip_dir is not None and bed_dip is not None:
        bed_dip_dir = (bed_dip_dir + deccorr) % 360
        if header['overturned']:
            # MagIC: overturned beds have a dip greater than 90 towards the
            # opposite direction
            bed_dip_dir = (bed_dip_dir + 180) % 360
            bed_dip = 180. - bed_dip
    if (number('fold_azimuth') or 0) != 0 or (number('fold_plunge') or 0) != 0:
        print('-W- {}: the header gives a fold axis ({}/{}), which is not applied'.format(
            mag_file, header['fold_azimuth'], header['fold_plunge']))

    # specimen, sample, site, location
    sample = specname[:specnum] if specnum != 0 else specname
    if samp_con == '8':
        if specname.count('_') < 2:
            message = '{}: naming convention 8 needs names of the form site_sample_specimen'.format(specname)
            print(message)
            return False, message
        sample, site = pmag.parse_site(specname, samp_con, Z)[1:]
    else:
        site = pmag.parse_site(sample, samp_con, Z)
    methods = gmeths.split(':')
    if deccorr != 0:
        if 'SO-MAG' in methods:
            del methods[methods.index('SO-MAG')]
        methods.append('SO-CMD-NORTH')
    method_codes = ':'.join(methods)
    SpecRecs.append({'specimen': specname, 'sample': sample,
                     'volume': '%10.3e' % (vol) if vol else "",
                     'citations': "This study", 'method_codes': ""})
    labaz, labdip = pmag.orient(az, pl, or_con) if az is not None and pl is not None else (None, None)
    if sample != "":
        # the fields that the file gives; a sample already in the samples file of the output
        # directory keeps its other columns (e.g. position, lithology)
        SampRec = {'sample': sample, 'site': site, 'method_codes': method_codes,
                   'azimuth_dec_correction': '%7.1f' % (deccorr)}
        if labaz is not None:
            SampRec['azimuth'], SampRec['dip'] = '%7.1f' % (labaz), '%7.1f' % (labdip)
        if bed_dip_dir is not None and bed_dip is not None:
            SampRec['bed_dip_direction'], SampRec['bed_dip'] = '%7.1f' % (bed_dip_dir), '%7.1f' % (bed_dip)
        existing = next((x for x in SampRecs if x.get('sample', "") == sample), None)
        if existing is None:
            SampRecs.append(dict(SampRec, citations="This study"))
        else:
            existing.update(SampRec)
    SiteRecs.append({'site': site, 'location': location, 'lat': lat, 'lon': lon,
                     'method_codes': "", 'citations': "This study"})
    LocRecs.append({'location': location, 'lat_n': lat, 'lon_e': lon, 'lat_s': lat, 'lon_w': lon,
                    'method_codes': "", 'citations': "This study", 'location_type': ""})

    # measurements: the treatment of each step from its label (see Info)
    tdec = [0, 90, 0, 180, 270, 0]   # lab field of anisotropy positions 1-6:
    tinc = [0, 0, 90, 0, 0, -90]     # +x, +y, +z, -x, -y, -z
    MeasRecs, unreadable, mismatch = [], [], 0
    for k, step in enumerate(steps):
        treatment = _2g_bin_treatment(step['treatment'], experiment)
        if treatment is None:
            unreadable.append("{} ('{}')".format(k + 1, step['treatment']))
            continue
        kind, value, code = treatment
        code = code // 10 if code >= 10 else code  # XX.10 and XX.1 are the same code
        rec = {'specimen': specname, 'quality': 'g', 'standard': 'u', 'meas_temp': '273',
               'treat_temp': '273', 'treat_ac_field': '0', 'treat_dc_field': '0',
               'treat_dc_field_phi': '0', 'treat_dc_field_theta': '0',
               'dir_dec': step['dec'], 'dir_inc': step['inc'],
               'geo_dec': step['geo_dec'], 'geo_inc': step['geo_inc'],
               'magn_moment': '%10.3e' % (float(step['moment']) * 1e-3),  # Am^2 from emu
               'citations': 'This study', 'analysts': user, 'instrument_codes': inst}
        for axis in 'xyz':
            if step[axis + '_sigma']:
                rec['magn_{}_sigma'.format(axis)] = '%10.3e' % (float(step[axis + '_sigma']) * 1e-3)
        if vol and step['moment_volume']:
            # the moment per volume stored with the step should follow from the header volume
            try:
                stored = float(step['moment_volume'])
                if stored and abs(float(step['moment']) / stored / vol_cc - 1) > 0.01:
                    mismatch += 1
            except ValueError:
                pass
        if kind == 'AF':
            rec['treat_ac_field'] = '%10.3e' % (value * 1e-3)  # tesla from mT
        elif kind == 'T':
            rec['treat_temp'] = '%.2f' % (value + 273.)  # kelvin
        field = '%10.3e' % (float(labfield) * 1e-6)  # tesla from microtesla
        if kind == 'NRM':
            lt, lp = 'LT-NO', ''
        elif experiment == 'Demag':
            lt, lp = ('LT-AF-Z', 'LP-DIR-AF') if kind == 'AF' else ('LT-T-Z', 'LP-DIR-T')
        elif experiment == 'PI':
            lp = 'LP-PI-TRM'
            lt = {0: 'LT-T-Z', 1: 'LT-T-I', 2: 'LT-PTRM-I', 3: 'LT-PTRM-MD', 4: 'LT-PTRM-AC'}.get(code)
            if lt is None:
                print('-W- {}: step {} has an unknown paleointensity code and is left out'.format(
                    specname, step['treatment']))
                continue
            if code in (1, 2):
                rec.update(treat_dc_field=field, treat_dc_field_phi=str(labfield_phi),
                           treat_dc_field_theta=str(labfield_theta))
        elif experiment in ('ATRM', 'AARM'):
            lp = 'LP-AN-TRM' if experiment == 'ATRM' else 'LP-AN-ARM'
            if code == 0:
                lt = 'LT-T-Z' if experiment == 'ATRM' else 'LT-AF-Z'
            elif experiment == 'ATRM' and code == 7:  # alteration check, in the +x position
                lt = 'LT-PTRM-I'
                rec.update(treat_dc_field=field, treat_dc_field_phi='0', treat_dc_field_theta='0')
            elif 1 <= code <= 6:
                lt = 'LT-T-I' if experiment == 'ATRM' else 'LT-AF-I'
                rec.update(treat_dc_field=field, treat_dc_field_phi=str(tdec[code - 1]),
                           treat_dc_field_theta=str(tinc[code - 1]))
            else:
                print('-W- {}: step {} has an unknown anisotropy position and is left out'.format(
                    specname, step['treatment']))
                continue
        else:  # CR
            lp = 'LP-CR-TRM'
            if code == 0:
                lt = 'LT-T-Z'
            else:
                lt = 'LT-PTRM-I' if code == 7 else 'LT-T-I'
                rec.update(treat_dc_field=field, treat_dc_field_phi=str(labfield_phi),
                           treat_dc_field_theta=str(labfield_theta))
                rate = cooling_times_list[-1] if code == 7 else (
                    cooling_times_list[code - 1] if code <= len(cooling_times_list) else None)
                if rate is None:
                    print('-W- {}: step {} has no cooling rate in cooling_times_list and is left '
                          'out'.format(specname, step['treatment']))
                    continue
                rec['description'] = 'cooling_rate:{}:K/min'.format(rate)  # as thellier_gui reads it
        if experiment != 'Demag' and lt not in ('LT-NO', 'LT-T-Z', 'LT-AF-Z', 'LT-PTRM-MD') and not labfield:
            message = 'labfield is needed for the in-field steps of a {} experiment'.format(experiment)
            print(message)
            return False, message
        rec['method_codes'], rec['protocol'], rec['label'] = lt, lp, step['treatment']
        MeasRecs.append(rec)
    if unreadable:
        print('-W- {}: step(s) {} have no treatment value and are left out'.format(
            specname, ', '.join(unreadable)))
    if mismatch:
        print('-W- {}: the moment per volume stored with {} step(s) was not computed with the '
              'volume of the header ({} cc); magn_volume is computed with the header volume'.format(
                  mag_file, mismatch, header['volume']))
    if not MeasRecs:
        print("no measurements in", mag_file)
        return False, "no measurements in " + mag_file
    if infer_direction:
        found, message = _fill_lab_field_direction(MeasRecs, os.path.basename(mag_file), fallback=None, fmt='%g')
        if not found:
            return False, message

    # each step stores its direction in geographic coordinates too. A step whose stored direction
    # does not follow from the header orientation, while most steps of the specimen do, was
    # probably remeasured and rejected: it is marked b. When most steps do not follow from it,
    # the orientation itself is in doubt (e.g. changed after the measurements), and it is reported.
    if labaz is not None:
        misfits = []
        for rec in MeasRecs:
            try:
                geo = pmag.dogeo(float(rec['dir_dec']), float(rec['dir_inc']), labaz, labdip)
                stored = (float(rec['geo_dec']), float(rec['geo_inc']))
                misfits.append(float(pmag.angle(geo, stored)[0]))
            except (KeyError, ValueError):
                misfits.append(None)
        checked = [m for m in misfits if m is not None]
        off = [k for k, m in enumerate(misfits) if m is not None and m > 1.]
        if off and len(off) <= len(checked) / 2.:
            for k in off:
                MeasRecs[k]['quality'] = 'b'
                MeasRecs[k]['description'] = '; '.join(
                    [x for x in ('the geographic direction stored with this step is {:.1f} degrees from the one '
                                 'given by the header orientation (probably a rejected remeasurement)'.format(misfits[k]),
                                 MeasRecs[k].get('description')) if x])
            print('-W- {}: {} step(s) have a stored geographic direction that does not follow from the header '
                  'orientation, unlike the other steps, and are marked b: {}'.format(
                      mag_file, len(off), ', '.join(MeasRecs[k]['label'] for k in off)))
        elif off:
            print('-W- {}: the geographic directions stored with {} of {} steps do not follow from the header '
                  'orientation (up to {:.0f} degrees); the orientation may have been changed after the '
                  'measurements'.format(mag_file, len(off), len(checked), max(misfits[k] for k in off)))
    if experiment == 'AARM' and (sum(r['method_codes'] == 'LT-AF-Z' for r in MeasRecs) !=
                                 sum(r['method_codes'] == 'LT-AF-I' for r in MeasRecs)):
        print('-W- {}: an AARM experiment needs a baseline (XXX.0) before each in-field step (XXX.1 to '
              'XXX.6); ipmag.aarm_magic and thellier_gui pair them'.format(mag_file))

    # the protocol of the experiment: for Demag, thermal, alternating field or both
    protocols = [p for p in ('LP-DIR-T', 'LP-DIR-AF', 'LP-PI-TRM', 'LP-AN-TRM', 'LP-AN-ARM', 'LP-CR-TRM')
                 if p in {rec['protocol'] for rec in MeasRecs}]
    experiment_name = '_'.join([specname] + protocols)
    # replicates (the same label one after another): all kept (noave, the default), averaged
    # as vectors (DE-VM) with noave=False, or the last kept with savelast. The order of the file is kept.
    MeasOuts = []
    for rec in MeasRecs:
        same = (MeasOuts and MeasOuts[-1]['label'] == rec['label']
                and MeasOuts[-1]['method_codes'] == rec['method_codes']
                and MeasOuts[-1]['quality'] == rec['quality'] == 'g')
        if same and savelast:
            MeasOuts[-1] = rec
        elif same and not noave:
            MeasOuts[-1].setdefault('replicates', [MeasOuts[-1].copy()]).append(rec)
        else:
            MeasOuts.append(rec)
    for k, rec in enumerate(MeasOuts):
        replicates = rec.pop('replicates', None)
        if replicates:
            vectors = [pmag.dir2cart([float(r['dir_dec']), float(r['dir_inc']), float(r['magn_moment'])])
                       for r in replicates]
            dec, inc, moment = pmag.cart2dir(np.mean(vectors, axis=0))
            # the note goes first, so that a cooling rate stays readable at the end
            rec.update(dir_dec='%.1f' % dec, dir_inc='%.1f' % inc, magn_moment='%10.3e' % moment,
                       description='; '.join([x for x in ('mean of {} measurements'.format(len(replicates)),
                                                          rec.get('description')) if x]))
            rec['method_codes'] += ':DE-VM'
            for axis in 'xyz':  # no single standard deviation for a mean
                rec.pop('magn_{}_sigma'.format(axis), None)
        if vol:
            rec['magn_volume'] = '%10.3e' % (float(rec['magn_moment']) / vol)  # A/m
        rec['method_codes'] = ':'.join([rec['method_codes']] + protocols)
        rec['experiment'] = experiment_name
        rec['measurement'] = '{}-{}'.format(experiment_name, k + 1)
        rec['sequence'] = str(k + 1)
        rec['treat_step_num'] = str(k + 1)
        rec['software_packages'] = pmag.get_version()
        del rec['protocol'], rec['label'], rec['geo_dec'], rec['geo_inc']
    SpecRecs[0]['method_codes'] = ':'.join(protocols)

    # save to files
    con = cb.Contribution(output_dir_path, read_tables=[])
    con.add_magic_table_from_data(dtype='measurements', data=MeasOuts)
    con.add_magic_table_from_data(dtype='specimens', data=SpecRecs)
    con.add_magic_table_from_data(dtype='samples', data=SampRecs)
    con.add_magic_table_from_data(dtype='sites', data=SiteRecs)
    con.add_magic_table_from_data(dtype='locations', data=LocRecs)
    con.write_table_to_file('measurements', custom_name=meas_file)
    con.write_table_to_file('specimens', custom_name=spec_file)
    con.write_table_to_file('samples', custom_name=samp_file)
    con.write_table_to_file('sites', custom_name=site_file)
    con.write_table_to_file('locations', custom_name=loc_file)
    return True, os.path.join(output_dir_path, meas_file)

# 2G ascii file conversion


def _2g_asc(dir_path=".", mag_file="", meas_file='measurements.txt',
            spec_file="specimens.txt", samp_file="samples.txt", site_file="sites.txt",
            loc_file="locations.txt", lat="",lon="",or_con='5', specnum=0, samp_con='2',
            gmeths="FS-FD:SO-POM", location="Not Specified", inst="", user="", noave=True, input_dir="",
            savelast=False,experiment="Demag"):

    """
    Convert 2G ascii format file to MagIC file(s)

    Parameters
    ----------
    dir_path : str
        output directory, default "."
    mag_file : str
        input file name
    meas_file : str
        output measurement file name, default "measurements.txt"
    spec_file : str
        output specimen file name, default "specimens.txt"
    samp_file: str
        output sample file name, default "samples.txt"
    site_file : str
        output site file name, default "sites.txt"
    loc_file : str
        output location file name, default "locations.txt"
    or_con : number
        orientation convention, default '5' (the convention of the 2G
        software), see info below
    specnum : int
        number of characters to designate a specimen, default 0
    samp_con : str
        (specimen/)sample/site naming convention, default '2', see info below
    gmeths : str
        sampling method codes, default "FS-FD:SO-POM", see info below
    location : str
        location name, default "Not Specified"
    lat : float
        latitude of site
    lon : float
        longitude of site
    inst : str
        instrument, default ""
    user : str
        user name, default ""
    noave : bool
       do not average replicate measurements, default True (every measurement is kept)
    savelast : bool
       take the last measurement if replicates at treatment step, default is False
    input_dir : str
        input file directory IF different from dir_path, default ""
    experiment : str
        experiment type, see info below;  default is Demag

    Returns
    ---------
    Tuple : (True or False indicating if conversion was successful, path of
        the measurements file written, or an error message)


    Info
    ----------
    Orientation convention:
        [1] Lab arrow azimuth= mag_azimuth; Lab arrow dip=-field_dip
            i.e., field_dip is degrees from vertical down - the hade
        [2] Lab arrow azimuth = mag_azimuth-90; Lab arrow dip = -field_dip
            i.e., mag_azimuth is strike and field_dip is hade
        [3] Lab arrow azimuth = mag_azimuth; Lab arrow dip = 90-field_dip
            i.e.,  lab arrow same as field arrow, but field_dip was a hade.
        [4] lab azimuth and dip are same as mag_azimuth, field_dip
        [5] lab azimuth is same as mag_azimuth,lab arrow dip=field_dip-90 [default]
        [6] Lab arrow azimuth = mag_azimuth-90; Lab arrow dip = 90-field_dip
        [7] all others you will have to either customize your
            self or e-mail ltauxe@ucsd.edu for help.

   Sample naming convention:
        [1] XXXXY: where XXXX is an arbitrary length site designation and Y
            is the single character sample designation.  e.g., TG001a is the
            first sample from site TG001.
        [2] XXXX-YY: YY sample from site XXXX (XXX, YY of arbitrary length) [default]
        [3] XXXX.YY: YY sample from site XXXX (XXX, YY of arbitrary length)
        [4-Z] XXXX[YYY]:  YYY is sample designation with Z characters from site XXX
        [5] site name = sample name
        [6] site name entered in site_name column in the orient.txt format input file  -- NOT CURRENTLY SUPPORTED
        [7-Z] [XXX]YYY:  XXX is site designation with Z characters from samples  XXXYYY
       [8] siteName_sample_specimen: the three are differentiated with '_'

    Sampling method codes:
         FS-FD field sampling done with a drill
         FS-H field sampling done with hand samples
         FS-LOC-GPS  field location done with GPS
         FS-LOC-MAP  field location done with map
         SO-POM   a Pomeroy orientation device was used
         SO-ASC   an ASC orientation device was used
         SO-MAG   orientation with magnetic compass
         SO-SUN   orientation with sun compass

    Experiment type:
        Demag:
            AF and/or Thermal
        NOTE: no other experiment types supported yet - please post request on github.org/PmagPy/PmagPy
    """
    from functools import reduce
    # format and fix variables

    if mag_file.split('.')[-1].lower()!='asc':
        print ('file name must have .asc termination')
        return False, 'file name must have .asc termination'
    else:
        specname=""
        for part in os.path.basename(mag_file).split('.')[0:-1]:
            specname=specname+'.'+part
        specname=specname.strip('.')
        print ('importing ',specname)
        specnum = int(specnum)
    specnum = -specnum
    input_dir_path, dir_path = pmag.fix_directories(input_dir, dir_path)

    Z = 1
    if samp_con:
        samp_con, Z, message = pmag.parse_samp_con(samp_con)
        if message:
            print(message)
            return False, message
        if samp_con == "6":
            print('Naming convention option [6] not currently supported')
            return False, 'Naming convention option [6] not currently supported'
    if not mag_file:
        print("mag file is required input")
        return False, "mag file is required input"
    output_dir_path = dir_path
    mag_file_path = pmag.resolve_file_name(mag_file, input_dir_path)
    version_num=pmag.get_version()
    meas_reqd_columns=['specimen','quality','method_codes',\
                       'citations','standard',\
                       'treat_temp','treat_ac_field','treat_dc_field',\
                      'treat_dc_field_phi','treat_dc_field_theta','meas_temp',\
                      'dir_dec','dir_inc','magn_moment','software_packages']
    spec_reqd_columns=['specimen','sample','method_codes','volume',\
                       'citations',]
    samp_reqd_columns=['sample','site','method_codes',\
                       'citations','azimuth','azimuth_dec_correction','dip',\
                      'bed_dip','bed_dip_direction']
    site_reqd_columns=['site','location','lat','lon','geologic_classes','geologic_types','lithologies',\
                      'citations','method_codes']
    loc_reqd_columns=['location','location_type','geologic_classes','lithologies',\
                      'citations','method_codes','lat_s','lat_n','lon_w','lon_e','age_low','age_high',\
                     'age_unit']
    meta_dict={}
    try:
        lines = []
        if os.path.isfile(mag_file_path):
            with open(mag_file_path, encoding='latin-1') as f:
                lines = f.read().splitlines()
        if len(lines) < 2:
            print("you must provide a valid mag_file")
            return False, "you must provide a valid mag_file"
        line1=lines[1].split()
        if 'NAME' in line1[0]: # this is a file with meta data
            # by name, as a spreadsheet can have added columns
            meta_dict = {name.strip(): value for name, value in zip(lines[1].split('\t'), lines[2].split('\t'))
                         if name.strip()}
            names = [name.strip() for name in lines[3].split('\t')]
            columns=['DEMAG','CD','CI','ISD','ISI','RD','RI','M','J']
            missing = [column for column in columns if column not in names]
            if missing:
                message = '{}: the column(s) {} are missing'.format(mag_file, ', '.join(missing))
                print('-W- ' + message)
                return False, message
            meas_df = pd.read_csv(mag_file_path, sep='\t', skiprows=4, header=None, encoding='latin-1')
            meas_df = meas_df[[names.index(column) for column in columns]]
            meas_df.columns=columns
        else:
            meas_df=pd.read_csv(mag_file_path,sep=r"\s+",header=0,encoding='latin-1') # no meta data

    except Exception as ex:
        print('ex', ex)
        print("bad asc file")
        return False, "bad asc file"

    sample = specname[:specnum] if specnum != 0 else specname
    if samp_con=='8':
        if specname.count('_') < 2:
            message = '{}: naming convention 8 needs names of the form site_sample_specimen'.format(specname)
            print(message)
            return False, message
        sample, site = pmag.parse_site(specname, samp_con, Z)[1:]
    else:
        site = pmag.parse_site(sample, samp_con, Z)
    # the header columns follow those of the binary file: core azimuth and plunge (CA, CP),
    # bedding dip direction and dip (DA, DP), the overturned flag (O), the fold axis (FA, FP)
    # and the declination correction (MD), which is added to the azimuths
    def header_number(key):
        try:
            return float(meta_dict.get(key, '').strip())
        except ValueError:
            return None
    deccorr = header_number('MD') or 0.
    samp_methods = gmeths.split(':')
    if deccorr != 0:
        if 'SO-MAG' in samp_methods:
            del samp_methods[samp_methods.index('SO-MAG')]
        samp_methods.append('SO-CMD-NORTH')
    if (header_number('FA') or 0) != 0 or (header_number('FP') or 0) != 0:
        print('-W- {}: the header gives a fold axis ({}/{}), which is not applied'.format(
            mag_file, meta_dict['FA'], meta_dict['FP']))
# start by creating the measurements table
    meas_magic_df=pd.DataFrame(columns=meas_reqd_columns)
    meas_magic_df['dir_dec']=meas_df['CD'].values
    meas_magic_df['dir_inc']=meas_df['CI'].values
    meas_magic_df['magn_moment']=meas_df['M'].astype('float')*1e-3 # convert from emu to Am2
    meas_magic_df = meas_magic_df.astype(object).fillna("")
    meas_magic_df['treat_dc_field']=0
    meas_magic_df['treat_dc_field_phi']=0
    meas_magic_df['treat_dc_field_theta']=0
    meas_magic_df['treat_ac_field']=0.
    meas_magic_df['treat_temp']=273.
    meas_magic_df['meas_temp']=273
    meas_magic_df['specimen']=specname
    meas_magic_df['standard']='u'
#    meas_magic_df['measurement']=range(len(meas_df))
#    meas_magic_df['sequence']=range(len(meas_df))
    meas_magic_df['quality']='g'
    meas_magic_df['citations']='This study'
    meas_magic_df['DEMAG']=meas_df['DEMAG'].values
    meas_magic_df['method_codes']=""
    meas_magic_df['software_packages']=pmag.get_version()
    if experiment != 'Demag':
        print('experiment', experiment, 'is not supported for 2G ascii files (Demag only)')
        return False, 'experiment {} is not supported for 2G ascii files (Demag only)'.format(experiment)
    # the treatment of each step from its label, as for the binary files (NRM, 350C, 20mT,
    # or a temperature without a unit); steps without a value are left out
    keep, unreadable = [], []
    for k, label in enumerate(meas_magic_df['DEMAG'].astype(str)):
        treatment = _2g_bin_treatment(label, 'Demag')
        if treatment is None:
            unreadable.append("{} ('{}')".format(k + 1, label.strip()))
            keep.append(False)
            continue
        keep.append(True)
        kind, value, code = treatment
        row = meas_magic_df.index[k]
        meas_magic_df.loc[row, 'treat_temp'] = value + 273. if kind == 'T' else 273.
        meas_magic_df.loc[row, 'treat_ac_field'] = value * 1e-3 if kind == 'AF' else 0.
        meas_magic_df.loc[row, 'method_codes'] = {'NRM': 'LT-NO', 'T': 'LT-T-Z', 'AF': 'LT-AF-Z'}[kind]
    if unreadable:
        print('-W- {}: step(s) {} have no treatment value and are left out'.format(
            specname, ', '.join(unreadable)))
    labels = meas_magic_df['DEMAG'].astype(str).str.strip()
    without_unit = labels[labels.str.match(r'[0-9.]+$')]
    if len(without_unit) and labels.str.match(r'[0-9.]+\s*mT$', case=False).any():
        print('-W- {}: {} step(s) have no unit ({} ...) and are read as temperatures, while others are in mT'.format(
            specname, len(without_unit), without_unit.iloc[0]))
    moments = pd.to_numeric(meas_df['M'], errors='coerce').abs().values
    if len(moments) > 1 and moments[0] > 0 and np.nanmax(moments) > 100 * moments[0]:
        print('-W- {}: the moment grows {:.0f} times over the steps, as in an acquisition experiment (IRM, ARM), '
              'not a demagnetization; the steps are written as demagnetization steps'.format(
                  specname, np.nanmax(moments) / moments[0]))
    header_names = names if meta_dict else [str(name).strip() for name in meas_df.columns]
    field_columns = [name for name in header_names if name.startswith('B (')]
    if field_columns:
        print('-W- {}: the column {} is not read'.format(specname, field_columns[0]))
    meas_magic_df = meas_magic_df[keep]
    meths=list(meas_magic_df['method_codes'].unique())
    if 'LT-T-Z' in meths and experiment=='Demag':
        meths.append('LP-DIR-T')
    if 'LT-AF-Z' in meths and experiment=='Demag':
        meths.append('LP-DIR-AF')


    exp_methods,methods="",""
    for meth in meths:
        exp_methods=exp_methods+"_"+meth
        methods=methods+':'+meth
    methods=methods.strip(':')
    meas_magic_df['experiment']=specname+exp_methods
    meas_magic_df.drop(columns=['DEMAG'],inplace=True)
    meas_dicts=meas_magic_df.to_dict('records')
    if savelast:
        # keep the last of replicate steps (the same treatment one after another)
        key = lambda r: (r['method_codes'], r['treat_temp'], r['treat_ac_field'])
        meas_dicts = [r for k, r in enumerate(meas_dicts)
                      if k == len(meas_dicts) - 1 or key(meas_dicts[k + 1]) != key(r)]
        noave = True
    dicts=pmag.measurements_methods3(meas_dicts,noave)

    pmag.magic_write(dir_path+'/'+meas_file,dicts,'measurements')
# now do specimens table
    spec_dict={}
    for col in spec_reqd_columns:
        spec_dict[col]="" # initialize specimen dictionary
    spec_dict['specimen']=specname
    spec_dict['sample']=sample
    spec_dict['method_codes']=methods
    spec_dict['citations']='This study'
    if meta_dict and header_number('GM'):  # the size is in g
        spec_dict['weight']=float(meta_dict['SIZE'])*1e-3 # convert to kg
    elif meta_dict:
        spec_dict['volume']=float(meta_dict['SIZE'])*1e-6 # convert to m^3
    pmag.magic_write(dir_path+'/'+spec_file,[spec_dict],'specimens')
    # sample table
    samp_dict={}
    for col in samp_reqd_columns:
        samp_dict[col]="" # initialize specimen dictionary
    samp_dict['site']=site
    samp_dict['sample']=sample
    samp_dict['method_codes']=':'.join(samp_methods)
    samp_dict['citations']='This study'
    if meta_dict:
        samp_dict['azimuth_dec_correction'] = deccorr
        azimuth, plunge = header_number('CA'), header_number('CP')
        if azimuth is not None and plunge is not None:
            labaz, labdip = pmag.orient((azimuth + deccorr) % 360, plunge, or_con)
            samp_dict['azimuth']=labaz
            samp_dict['dip']=labdip
        bed_dip_direction, bed_dip = header_number('DA'), header_number('DP')
        if bed_dip_direction is not None and bed_dip is not None:
            bed_dip_direction = (bed_dip_direction + deccorr) % 360
            if (header_number('O') or 0) != 0:  # overturned: dip direction + 180, dip 180 - dip
                bed_dip_direction, bed_dip = (bed_dip_direction + 180) % 360, 180. - bed_dip
            samp_dict['bed_dip_direction']=bed_dip_direction
            samp_dict['bed_dip']=bed_dip
    pmag.magic_write(dir_path+'/'+samp_file,[samp_dict],'samples')
    # sites table
    site_dict={}
    for col in site_reqd_columns:
        site_dict[col]="" # initialize specimen dictionary
    site_dict['site']=site
    site_dict['location']=location
    site_dict['lat'], site_dict['lon'] = lat, lon
    site_dict['method_codes']=methods
    site_dict['citations']='This study'
    pmag.magic_write(dir_path+'/'+site_file,[site_dict],'sites')
    # locations table
    loc_dict={}
    for col in loc_reqd_columns:
        loc_dict[col]="" # initialize specimen dictionary
    loc_dict['location']=location
    loc_dict['lat_s'] = loc_dict['lat_n'] = lat
    loc_dict['lon_w'] = loc_dict['lon_e'] = lon
    loc_dict['method_codes']=methods
    loc_dict['citations']='This study'
    pmag.magic_write(dir_path+'/'+loc_file,[loc_dict],'locations')
    return True, os.path.join(dir_path, meas_file)


# 2G tab-delimited export (.DAT) conversion

# a temperature at or below this (degrees C), with no field applied, is the untreated NRM:
# the 2G software writes the room temperature (20 or 25) in the Temp C column of the NRM row
_2G_TAB_ROOM_TEMP = 30.


def _2g_tab_number(value):
    """the number in a field of a 2G tab-delimited export, or None if it is empty or NA"""
    value = str(value).strip().strip('"')
    if value in ('', 'NA'):
        return None
    try:
        return float(value)
    except ValueError:
        return None


def _2g_tab_read(mag_file_path):
    """
    Read a tab-delimited export (.DAT) of the 2G Enterprises magnetometer
    software.

    The first line names the columns, which depend on the export settings of
    the laboratory. Rows with another number of fields than the header are
    not read: an interrupted measurement (repeated on the next row) has fewer
    fields. Two rows written on one line, with the line break between them
    missing, have one field fewer than twice the header, and the field where
    they meet ends with the Sample ID that begins the line; they are split
    into their two rows. Other lines with more fields are not read. Some
    exports repeat a column (e.g. X corr); the first is read, and a repeat
    with other values is reported.

    Parameters
    ----------
    mag_file_path : str
        path to the file

    Returns
    -------
    columns : list of str, the column names, without repeats
    rows : list of dict, one per row read: the fields by column name, with
        'line', the line number in the file
    bad_lines : list of (line number, number of fields, number of fields of
        the header), the rows not read
    repeated : list of str, the columns that are repeated with other values
    split_lines : list of int, the line numbers of lines read as two rows
    """
    with open(mag_file_path, 'rb') as f:
        text = f.read().decode('latin-1')
    lines = text.replace('\r\n', '\n').replace('\r', '\n').split('\n')
    header = [name.strip().strip('"') for name in lines[0].split('\t')]
    if 'Sample ID' not in header:
        raise ValueError('not a 2G tab-delimited export: the first line has no Sample ID column')
    first = {}
    for k, name in enumerate(header):
        first.setdefault(name, k)
    rows, bad_lines, repeated, split_lines = [], [], [], []
    n = len(header)
    for number, line in enumerate(lines[1:], start=2):
        if not line.strip():
            continue
        fields = line.split('\t')
        parts = [fields]
        if len(fields) == 2 * n - 1 and header[0] == 'Sample ID':
            name, joined = fields[0], fields[n - 1]
            if name.strip() and joined.endswith(name) and len(joined) > len(name):
                parts = [fields[:n - 1] + [joined[:-len(name)]], [name] + fields[n:]]
                split_lines.append(number)
        if any(len(part) != n for part in parts):
            bad_lines.append((number, len(fields), n))
            continue
        for part in parts:
            row = {name: part[k].strip() for name, k in first.items()}
            for k, name in enumerate(header):
                if k != first[name] and part[k].strip() != row[name] and name not in repeated:
                    repeated.append(name)
            row['line'] = number
            rows.append(row)
    return list(first), rows, bad_lines, repeated, split_lines


def _2g_tab_times(rows):
    """
    The Sample Timestamp of each row as a datetime, or None if the rows
    cannot all be read with one date format. The 2G software writes the date
    in the format of the computer's settings (e.g. 07/22/20 1956 or 20/12/13
    2137), so month/day/year, year/month/day and day/month/year are tried,
    and one is used only if it is the only one that reads every row.
    """
    import datetime
    stamps = [row.get('Sample Timestamp', '').strip() for row in rows]
    if not all(stamps):
        return None
    readings = []
    for fmt in ('%m/%d/%y %H%M', '%y/%m/%d %H%M', '%d/%m/%y %H%M'):
        try:
            readings.append([datetime.datetime.strptime(stamp, fmt) for stamp in stamps])
        except ValueError:
            continue
    return readings[0] if len(readings) == 1 else None


def _2g_tab_treatment(row):
    """
    The treatment of a row of a 2G tab-delimited export: (kind, value), with
    kind 'NRM', 'AF' (value in tesla) or 'T' (value in kelvin), or
    ('skip', reason) for a row that is not a step of a demagnetization.
    """
    treatment = row.get('Treatment Type', '').strip().strip('"').lower()
    fields = [_2g_tab_number(row.get(name, '')) for name in ('AF X', 'AF Y', 'AF Z')]
    fields = [field for field in fields if field is not None]
    field = max(fields) if fields else 0.  # Oe
    temp = _2g_tab_number(row.get('Temp C', ''))
    if (treatment.startswith('degauss') and 'arm' in treatment) or treatment == 'irm':
        return 'skip', 'treatment type {}'.format(row['Treatment Type'])
    if treatment.startswith('degauss'):
        return ('AF', field * 1e-4) if field > 0 else ('NRM', 0.)  # Oe to tesla
    if treatment.startswith('thermal'):
        if temp is None:
            return 'skip', 'no temperature'
        if temp < 0:
            return 'skip', 'temperature below 0 C'
        return ('T', temp + 273.) if temp > _2G_TAB_ROOM_TEMP else ('NRM', 0.)
    if treatment not in ('', 'none'):
        return 'skip', 'treatment type {}'.format(row['Treatment Type'])
    # no treatment type: from the fields
    for name in ('IRM Gauss', 'ARM Gauss'):
        if (_2g_tab_number(row.get(name, '')) or 0) > 0:
            return 'skip', 'an {} field'.format(name.split()[0])
    if temp is None and not fields:
        # e.g. a row whose temperature was not entered, between two thermal steps
        return 'skip', 'no treatment value (no temperature or field)'
    if temp is not None and temp < 0:
        return 'skip', 'temperature below 0 C'
    heated = temp is not None and temp > _2G_TAB_ROOM_TEMP
    if field > 0 and heated:
        return 'skip', 'both an alternating field and a temperature'
    if field > 0:
        return 'AF', field * 1e-4
    if heated:
        return 'T', temp + 273.
    return 'NRM', 0.


def _2g_tab(mag_file="", dir_path=".", input_dir_path="",
            meas_file="measurements.txt", spec_file="specimens.txt",
            samp_file="samples.txt", site_file="sites.txt", loc_file="locations.txt",
            specnum=0, samp_con='2', location="unknown", lat="", lon="",
            volume="", noave=True, meth_code="", instrument="", user="", tolerance=0.5,
            untreated="skip"):
    """
    Convert tab-delimited exports (.DAT) of the 2G Enterprises magnetometer
    software to MagIC format files.

    The 2G software exports measurements as a text file with a header row
    of column names ('Sample ID', 'Declination: Unrotated', 'Intensity',
    'X corr', 'AF Z', 'Temp C', 'Sample Azimiuth' [sic], ...). The columns
    present depend on the export settings of each laboratory, so they are
    read by name. A file can hold several specimens. This is not the 2G
    binary file (convert._2g_bin), which also has the extension .dat, nor
    its ascii export (convert._2g_asc).

    Parameters
    ----------
    mag_file : str or list of str
        input file name, or a list of file names; default "" converts every
        .dat file in input_dir_path
    dir_path : str
        output directory, default "."
    input_dir_path : str
        input file directory IF different from dir_path, default ""
    meas_file : str
        output measurement file name, default "measurements.txt"
    spec_file : str
        output specimen file name, default "specimens.txt"
    samp_file: str
        output sample file name, default "samples.txt"
    site_file : str
        output site file name, default "sites.txt"
    loc_file : str
        output location file name, default "locations.txt"
    specnum : int
        number of characters to designate a specimen, default 0
    samp_con : str
        sample/site naming convention, default '2', see info below
    location : str
        location name, default "unknown"
    lat : float or str
        latitude of the sites, default ""
    lon : float or str
        longitude of the sites, default ""
    volume : float or str
        specimen volume in cm^3, for the specimens of files without a Volume
        column, default "" (no volume, and no magn_volume)
    noave : bool
        do not average repeated measurements of a step, default True (every
        row is kept); with False, consecutive rows of a specimen with the
        same treatment are averaged as vectors (DE-VM)
    meth_code : str
        colon-delimited sample orientation method codes, default "" (written
        as SO-NO), e.g. FS-FD:SO-MAG
    instrument : str
        instrument code for the measurements, default ""
    user : str
        analyst, default ""
    tolerance : float
        largest angle in degrees allowed between a direction in the file and
        the same direction calculated by the converter (from the X/Y/Z corr
        components, or from the converted orientation and bedding) before a
        warning is printed, default 0.5
    untreated : str
        what to do with a row that has a direction but no treatment value (no
        temperature or field, e.g. Temp C NA): "skip" (default) leaves it out
        with a warning; "next" gives it the treatment of the next row of the
        specimen when that row is a thermal or alternating field step, as for
        a measurement made after the heating or demagnetization of that step
        before its value was entered; the description says so

    Returns
    ---------
    Tuple : (True or False indicating if conversion was successful, path of
        the measurements file written, or an error message)

    Info
    ----------
    Units, as written by the 2G software (and checked against the files):
        X corr, Y corr, Z corr   the moment in specimen coordinates, in emu
                                 (drift and tray corrected); magn_moment is
                                 their vector sum, in Am^2 (emu x 1e-3)
        Intensity                the moment divided by the volume set in the
                                 software (cm^3; 1 if none was set), in emu/cm^3;
                                 used, times the Volume column, only when the
                                 file has no X/Y/Z corr columns
        Volume                   specimen volume in cm^3; magn_volume (A/m) is
                                 the moment divided by it
        AF X, AF Y, AF Z         peak alternating field in Oe (0.1 mT)
        Temp C                   temperature in degrees C
    dir_dec and dir_inc are the Declination and Inclination: Unrotated
    columns (specimen coordinates). A row whose direction differs from that
    of its X/Y/Z corr components by more than tolerance, or whose Intensity
    is not the moment of the components divided by the volume (as in the
    specimen's other rows), is reported. Its Declination, Inclination and
    Intensity are entered as one set (the moment is the Intensity times the
    volume implied by the specimen's other rows), and the description gives
    the direction and moment of the components.

    Rows:
        A row with another number of fields than the header (an interrupted
        measurement that was repeated on the next row) is left out, with a
        warning giving its line number. Two rows written on one line, with
        the line break missing, are split, with a warning. Rows
        without a direction (e.g. susceptibility rows written between the
        thermal steps) are left out and counted. Long-core (continuous)
        measurements are not converted.
        Names in the Sample ID column are used without surrounding spaces.
        Names in one file that differ only in case (SYJLCk-4 and SYJLCK-4)
        are one specimen, with the first spelling, and a warning. A specimen
        in several files (e.g. measured in two sessions) is converted from
        all of them, with a warning: its rows in the order of their Sample
        Timestamp when every row has one in a date format that can be read
        unambiguously, and otherwise in the order of the files given.

    Treatments:
        The Treatment Type column, when the file has one, gives the kind of
        step: Degauss X, Y, & Z or Degauss Z is an alternating field step
        (LT-AF-Z) at the largest of AF X, AF Y and AF Z, and Thermal Demag a
        thermal step (LT-T-Z) at Temp C. Without it (or with None), a row with
        an alternating field is an AF step and a row with a temperature a
        thermal step. A row at 0 Oe, at 30 degrees C or less (the 2G
        software writes the room temperature, e.g. 20 or 25, for the NRM),
        or with Treatment Type None and no field, is the NRM (LT-NO). Rows
        with IRM or ARM treatments, with a temperature below 0 C, or with
        both a field and a temperature are left out with a warning, and so
        are rows with no temperature or field (NA; e.g. a measurement whose
        temperature was not entered, between two thermal steps) unless
        untreated is "next". The experiment of a specimen
        is LP-DIR-T, LP-DIR-AF, or both. The Sample Timestamp is not
        converted (its date format depends on the computer's settings); it
        orders the rows of a specimen in several files.

    Orientation:
        Sample Azimiuth and Sample Dip are converted with convention 5 of the
        2G software (MagIC dip = Sample Dip - 90); Mag Dev, when not 0, is
        added to the azimuth and the bedding dip direction (as in the 2G
        binary files; no text export with a non-zero Mag Dev has been seen).
        Formation Dip Azimuth and Formation Dip are the bedding dip direction
        and dip. The geographic and tilt-corrected directions calculated with
        them are compared with the Sample Rotated and Formation Rotated
        columns, when the file has them, and differences larger than tolerance
        are reported. A sample orientation of 0 and Sample Dip 90 (the
        default of the 2G software, with which the rotated directions are
        those in specimen coordinates) is written as it is, with a warning.
        Files without these columns hold directions in specimen coordinates
        only, and the samples are written without an orientation.

    Sample naming convention:
        [1] XXXXY: where XXXX is an arbitrary length site designation and Y
            is the single character sample designation.  e.g., TG001a is the
            first sample from site TG001.
        [2] XXXX-YY: YY sample from site XXXX (XXX, YY of arbitrary length) [default]
        [3] XXXX.YY: YY sample from site XXXX (XXX, YY of arbitrary length)
        [4-Z] XXXX[YYY]:  YYY is sample designation with Z characters from site XXX
        [5] site name = sample name
        [7-Z] [XXX]YYY:  XXX is site designation with Z characters from samples  XXXYYY
    """
    input_dir_path, output_dir_path = pmag.fix_directories(input_dir_path, dir_path)
    specnum = -int(specnum)
    samp_con, Z, message = pmag.parse_samp_con(samp_con if samp_con else '2')
    if message:
        print(message)
        return False, message
    if samp_con not in ('1', '2', '3', '4', '5', '7'):
        message = 'naming convention option [{}] is not supported'.format(samp_con)
        print(message)
        return False, message
    default_volume = _2g_tab_number(volume)
    if untreated not in ('skip', 'next'):
        message = 'untreated must be "skip" or "next", not {}'.format(untreated)
        print(message)
        return False, message

    # input files
    if isinstance(mag_file, (list, tuple)):
        mag_files = [pmag.resolve_file_name(f, input_dir_path) for f in mag_file]
    elif mag_file:
        mag_files = [pmag.resolve_file_name(mag_file, input_dir_path)]
    elif os.path.isdir(input_dir_path):
        mag_files = sorted(os.path.join(input_dir_path, f) for f in os.listdir(input_dir_path)
                           if f.lower().endswith('.dat'))
    else:
        mag_files = []
    if not mag_files:
        print('no .dat files found in', input_dir_path)
        return False, 'no .dat files found'

    # read the rows of each specimen, in the order of the files
    specimens = {}  # name: list of (file name, row)
    for path in mag_files:
        file_name = os.path.basename(path)
        try:
            columns, rows, bad_lines, repeated, split_lines = _2g_tab_read(path)
        except (IOError, ValueError) as ex:
            message = '{}: {}'.format(file_name, ex)
            print(message)
            return False, message
        if any('CONTINUOUS' in row.get('Meas. type', '').upper() for row in rows):
            message = '{}: long-core (continuous) measurements are not converted'.format(file_name)
            print(message)
            return False, message
        if 'Declination: Unrotated' not in columns or 'Inclination: Unrotated' not in columns:
            message = '{}: the file has no Declination: Unrotated and Inclination: Unrotated columns'.format(
                file_name)
            print(message)
            return False, message
        corr_columns = all(axis + ' corr' in columns for axis in 'XYZ')
        if not corr_columns and not ('Intensity' in columns and 'Volume' in columns):
            message = ('{}: the file has neither the X/Y/Z corr columns nor the Intensity and Volume '
                       'columns, so the moment cannot be read').format(file_name)
            print(message)
            return False, message
        for number, n_fields, n_header in bad_lines:
            print('-W- {}: line {} has {} fields, not {} as the header ({}); it is left out'.format(
                file_name, number, n_fields, n_header,
                'an interrupted measurement?' if n_fields < n_header else 'two rows on one line?'))
        for number in split_lines:
            print('-W- {}: line {} holds two rows, with the line break between them missing; it is read as '
                  'two rows'.format(file_name, number))
        for name in repeated:
            print('-W- {}: the column {} is repeated with other values; the first is read'.format(
                file_name, name))
        no_direction, not_sample, file_names = 0, 0, {}
        for row in rows:
            data_type = row.get('Data type', '').upper()
            if data_type not in ('', 'SAMPLE', 'NA'):
                not_sample += 1
                continue
            if (_2g_tab_number(row['Declination: Unrotated']) is None
                    or _2g_tab_number(row['Inclination: Unrotated']) is None):
                no_direction += 1
                continue
            name = row['Sample ID'].strip().strip('"')
            # names in one file that differ only in case are one specimen
            name = file_names.setdefault(name.upper(), name)
            row['file'] = file_name
            specimens.setdefault(name, []).append(row)
        if no_direction:
            print('-I- {}: {} row(s) without a direction (e.g. susceptibility) left out'.format(
                file_name, no_direction))
        if not_sample:
            print('-W- {}: {} row(s) of another data type than SAMPLE left out'.format(file_name, not_sample))
        spellings = {}
        for row in rows:
            name = row['Sample ID'].strip().strip('"')
            spellings.setdefault(name.upper(), set()).add(name)
        for key, names in spellings.items():
            if len(names) > 1:
                print('-W- {}: the names {} differ only in case and are read as one specimen, {}'.format(
                    file_name, ', '.join(sorted(names)), file_names.get(key, sorted(names)[0])))
    if not specimens:
        print('no measurements found in the 2G files')
        return False, 'no measurements found in the 2G files'

    SpecRecs, SampRecs, SiteRecs, MeasRecs = [], [], [], []
    orientations, site_names = {}, []
    skipped, default_orientation, rotated_only = {}, [], []
    for specimen, rows in specimens.items():
        files = []
        for row in rows:
            if row['file'] not in files:
                files.append(row['file'])
        if len(files) > 1:
            times = _2g_tab_times(rows)
            if times:
                rows = [row for _, k, row in sorted((t, k, row) for k, (t, row) in enumerate(zip(times, rows)))]
                print('-W- specimen {} is in {} files ({}); the rows of all are converted, in the order of '
                      'their Sample Timestamp'.format(specimen, len(files), ', '.join(files)))
            else:
                print('-W- specimen {} is in {} files ({}); the rows of all are converted, in that order (the '
                      'Sample Timestamp cannot be read unambiguously)'.format(specimen, len(files),
                                                                             ', '.join(files)))
        sample = specimen[:specnum] if specnum != 0 else specimen
        site = pmag.parse_site(sample, samp_con, Z)

        # volume (cm^3), from the first row that gives one
        volumes = [_2g_tab_number(row.get('Volume', '')) for row in rows]
        volumes = [v for v in volumes if v]
        vol_cc = volumes[0] if volumes else default_volume
        if len(set(volumes)) > 1:
            print('-W- {}: the rows give different volumes ({}); {} cm3 is used'.format(
                specimen, ', '.join('%g' % v for v in sorted(set(volumes))), '%g' % vol_cc))

        # orientation and bedding, from the first row that gives them
        def first_orientation(names):
            for row in rows:
                values = [_2g_tab_number(row.get(name, '')) for name in names]
                if all(v is not None for v in values):
                    return values, row
            return None, None
        azimuth_name = 'Sample Azimiuth' if 'Sample Azimiuth' in rows[0] else 'Sample Azimuth'
        sample_values, orientation_row = first_orientation([azimuth_name, 'Sample Dip'])
        bed_values, bedding_row = first_orientation(['Formation Dip Azimuth', 'Formation Dip'])
        mag_dev = (_2g_tab_number(orientation_row.get('Mag Dev', '')) or 0.) if orientation_row else 0.
        azimuth, dip, bed_dip_direction, bed_dip = "", "", "", ""
        if sample_values:
            azimuth = (sample_values[0] + mag_dev) % 360.
            dip = sample_values[1] - 90.  # convention 5
            if sample_values[0] == 0 and sample_values[1] == 90:
                default_orientation.append(specimen)
            changed = ['line {} of {}'.format(row['line'], row['file']) for row in rows
                       if _2g_tab_number(row.get(azimuth_name, '')) not in (None, sample_values[0])
                       or _2g_tab_number(row.get('Sample Dip', '')) not in (None, sample_values[1])]
            if changed:
                print('-W- {}: the sample orientation changes between rows ({}); that of line {} of {} is '
                      'used'.format(specimen, ', '.join(changed[:5]) + (', ...' if len(changed) > 5 else ''),
                                    orientation_row['line'], orientation_row['file']))
        elif any(_2g_tab_number(row.get('Declination: Sample Rotated', '')) is not None for row in rows):
            rotated_only.append(specimen)
        if bed_values:
            bed_dip_direction = (bed_values[0] + mag_dev) % 360.
            bed_dip = bed_values[1]

        # samples and sites
        if sample not in orientations:
            orientations[sample] = (azimuth, dip, bed_dip_direction, bed_dip)
            SampRec = {'sample': sample, 'site': site, 'citations': 'This study',
                       'method_codes': meth_code if meth_code else 'SO-NO'}
            if azimuth != "":
                SampRec['azimuth'] = '%7.2f' % (azimuth)
                SampRec['dip'] = '%7.2f' % (dip)
                SampRec['azimuth_dec_correction'] = '%7.2f' % (mag_dev)
                if mag_dev != 0 and 'SO-CMD-NORTH' not in SampRec['method_codes']:
                    SampRec['method_codes'] += ':SO-CMD-NORTH'
            if bed_dip_direction != "":
                SampRec['bed_dip_direction'] = '%7.2f' % (bed_dip_direction)
                SampRec['bed_dip'] = '%7.2f' % (bed_dip)
            if user:
                SampRec['analysts'] = user
            SampRecs.append(SampRec)
        elif orientations[sample] != (azimuth, dip, bed_dip_direction, bed_dip):
            print('-W- specimen {} has a different orientation or bedding from an earlier specimen of '
                  'sample {}; the sample keeps the first'.format(specimen, sample))
        if site not in site_names:
            site_names.append(site)
            SiteRecs.append({'site': site, 'location': location, 'lat': lat, 'lon': lon,
                             'citations': 'This study'})

        # measurements
        records, off_direction, off_intensity, off_geo, off_tilt = [], [], [], [], []
        treatments = [_2g_tab_treatment(row) for row in rows]
        for k, row in enumerate(rows):
            kind, value = treatments[k]
            untreated_note = None
            if kind == 'skip' and value.startswith(('no treatment value', 'no temperature')) and untreated == 'next':
                following = treatments[k + 1] if k + 1 < len(rows) else ('skip', '')
                if following[0] in ('T', 'AF'):
                    kind, value = following
                    untreated_note = ('no temperature or field in the file; entered with the treatment of the '
                                      'next row (untreated="next")')
                    print('-W- {}: line {} of {} has no treatment value; it is given that of the next row'.format(
                        specimen, row['line'], row['file']))
            if kind == 'skip':
                skipped.setdefault((row['file'], value), 0)
                skipped[(row['file'], value)] += 1
                continue
            dec = _2g_tab_number(row['Declination: Unrotated'])
            inc = _2g_tab_number(row['Inclination: Unrotated'])
            intensity = _2g_tab_number(row.get('Intensity', ''))
            # the Intensity column is the moment divided by the volume set in the software (1 if none)
            row_volume = _2g_tab_number(row.get('Volume', '')) or 1.
            corr = [_2g_tab_number(row.get(axis + ' corr', '')) for axis in 'XYZ']
            notes = [untreated_note] if untreated_note else []
            off = False
            if all(c is not None for c in corr):
                moment = math.sqrt(sum(c ** 2 for c in corr))  # emu
                if moment > 0:
                    off_direction.append(pmag.angle([dec, inc], pmag.cart2dir(corr)[:2])[0])
                    off = off_direction[-1] > tolerance
                if intensity:
                    off_intensity.append((moment / intensity, row_volume))
            elif intensity is not None and _2g_tab_number(row.get('Volume', '')):
                moment = intensity * row_volume
            else:
                skipped.setdefault((row['file'], 'no moment'), 0)
                skipped[(row['file'], 'no moment')] += 1
                continue
            if azimuth != "":
                geo = pmag.dogeo(dec, inc, azimuth, dip)
                stored = [_2g_tab_number(row.get(name, '')) for name in
                          ('Declination: Sample Rotated', 'Inclination: Sample Rotated')]
                if None not in stored:
                    off_geo.append(pmag.angle(geo, stored)[0])
                if bed_dip_direction != "":
                    tilt = pmag.dotilt(geo[0], geo[1], bed_dip_direction, bed_dip)
                    stored = [_2g_tab_number(row.get(name, '')) for name in
                              ('Declination: Formation Rotated', 'Inclination: Formation Rotated')]
                    if None not in stored:
                        off_tilt.append(pmag.angle(tilt, stored)[0])
            MeasRec = {'specimen': specimen, 'citations': 'This study', 'quality': 'g', 'standard': 'u',
                       'meas_temp': '273', 'treat_temp': '273', 'treat_ac_field': '0',
                       'treat_dc_field': '0', 'treat_dc_field_phi': '0', 'treat_dc_field_theta': '0',
                       'dir_dec': '%.2f' % (dec), 'dir_inc': '%.2f' % (inc),
                       'magn_moment': '%.4e' % (moment * 1e-3),  # Am^2 from emu
                       'software_packages': pmag.get_version()}
            if kind == 'AF':
                MeasRec['treat_ac_field'] = '%.4e' % (value)
                MeasRec['method_codes'] = 'LT-AF-Z'
            elif kind == 'T':
                MeasRec['treat_temp'] = '%.2f' % (value)
                MeasRec['method_codes'] = 'LT-T-Z'
            else:
                MeasRec['method_codes'] = 'LT-NO'
            if notes:
                MeasRec['description'] = '; '.join(notes)
            if all(c is not None for c in corr) and intensity:
                # checked below against the specimen's other rows, then removed
                MeasRec.update(implied_volume=moment / intensity, intensity=intensity, corr=corr,
                               corr_moment=moment, off_direction=off)
            if instrument:
                MeasRec['instrument_codes'] = instrument
            if user:
                MeasRec['analysts'] = user
            records.append(MeasRec)
        if off_direction and max(off_direction) > tolerance:
            print('-W- {}: {} row(s) have a direction more than {} degrees from that of their X/Y/Z corr '
                  'components (up to {:.2f})'.format(specimen, sum(a > tolerance for a in off_direction),
                                                    tolerance, max(off_direction)))
        # the Intensity column should be the moment of the components divided by the volume of the
        # file; a volume set in the software but not exported shows as the same ratio in every row
        off_volume = [(implied, expected) for implied, expected in off_intensity
                      if abs(implied / expected - 1) > 0.01]
        if off_volume:
            print('-W- {}: in {} row(s) the Intensity column is the moment of the X/Y/Z corr components '
                  'divided by about {:.3g} cm3, not by the volume of the file ({} cm3; 1 if none); '
                  'these rows are entered with the Intensity column'.format(
                      specimen, len(off_volume), np.median([v[0] for v in off_volume]),
                      '%g' % off_volume[0][1]))
        usual = np.median([implied for implied, expected in off_intensity]) if off_intensity else None
        for MeasRec in records:
            implied = MeasRec.pop('implied_volume', None)
            intensity = MeasRec.pop('intensity', None)
            corr = MeasRec.pop('corr', None)
            corr_moment = MeasRec.pop('corr_moment', None)
            off = MeasRec.pop('off_direction', False)
            if implied is None or not (off or abs(implied / usual - 1) > 0.01):
                continue
            # the Declination, Inclination and Intensity columns are entered as one set, and the components
            # are given in the description
            MeasRec['magn_moment'] = '%.4e' % (intensity * usual * 1e-3)  # Am^2 from emu
            corr_dec, corr_inc = pmag.cart2dir(corr)[:2]
            note = ('the X/Y/Z corr components give {:.2f}/{:.2f} and {:.4e} Am2, {:.2f} degrees from the '
                    'Declination and Inclination columns and {:.3f} times the moment of the Intensity column, '
                    'which are entered'.format(
                        corr_dec, corr_inc, corr_moment * 1e-3,
                        pmag.angle([float(MeasRec['dir_dec']), float(MeasRec['dir_inc'])], [corr_dec, corr_inc])[0],
                        implied / usual))
            MeasRec['description'] = '; '.join([x for x in (MeasRec.get('description'), note) if x])
        if off_geo and max(off_geo) > tolerance:
            print('-W- {}: the geographic directions calculated from the sample orientation differ from the '
                  'Sample Rotated columns by up to {:.2f} degrees'.format(specimen, max(off_geo)))
        if off_tilt and max(off_tilt) > tolerance:
            print('-W- {}: the tilt-corrected directions calculated from the bedding differ from the '
                  'Formation Rotated columns by up to {:.2f} degrees'.format(specimen, max(off_tilt)))
        if not records:
            print('-W- {}: no demagnetization steps; the specimen is left out'.format(specimen))
            continue
        if not noave:
            records = _2g_tab_average_repeats(records)

        # the experiment: thermal, alternating field, or both
        types = [rec['method_codes'] for rec in records]
        protocols = [code for meas_type, code in (('LT-T-Z', 'LP-DIR-T'), ('LT-AF-Z', 'LP-DIR-AF'))
                     if meas_type in types] or ['LP-NO']  # LP-NO: the NRM only
        experiment = specimen + '_' + '_'.join(protocols)
        for k, MeasRec in enumerate(records):
            MeasRec['method_codes'] = ':'.join([MeasRec['method_codes']] + protocols + (
                ['DE-VM'] if MeasRec.pop('averaged', False) else []))
            if vol_cc:
                MeasRec['magn_volume'] = '%.4e' % (float(MeasRec['magn_moment']) / (vol_cc * 1e-6))  # A/m
            MeasRec['experiment'] = experiment
            MeasRec['measurement'] = '{}-{}'.format(experiment, k + 1)
            MeasRec['treat_step_num'] = str(k + 1)
            MeasRec['sequence'] = str(len(MeasRecs) + 1)
            MeasRecs.append(MeasRec)
        SpecRec = {'specimen': specimen, 'sample': sample, 'citations': 'This study',
                   'experiments': experiment, 'method_codes': ':'.join(protocols)}
        if vol_cc:
            SpecRec['volume'] = '%.4e' % (vol_cc * 1e-6)  # m^3 from cm^3
        if user:
            SpecRec['analysts'] = user
        SpecRecs.append(SpecRec)

    for (file_name, reason), count in skipped.items():
        print('-W- {}: {} row(s) with {} left out'.format(file_name, count, reason))
    if default_orientation:
        print('-W- the sample orientation of {} specimen(s) ({}) is azimuth 0 and Sample Dip 90, the '
              'default of the 2G software; check that it was set'.format(
                  len(default_orientation), ', '.join(default_orientation[:5]) +
                  (', ...' if len(default_orientation) > 5 else '')))
    if rotated_only:
        print('-W- the files of {} specimen(s) ({}) give Sample Rotated directions but not the sample '
              'orientation (Sample Azimiuth and Sample Dip columns); the samples are written without an '
              'orientation'.format(len(rotated_only), ', '.join(rotated_only[:5]) +
                                   (', ...' if len(rotated_only) > 5 else '')))
    if not MeasRecs:
        print('no measurements found in the 2G files')
        return False, 'no measurements found in the 2G files'
    print('-I- {} measurements of {} specimens from {} file(s)'.format(
        len(MeasRecs), len(SpecRecs), len(mag_files)))

    LocRec = {'location': location, 'citations': 'This study'}
    if str(lat).strip() != "" and str(lon).strip() != "":
        LocRec['lat_n'], LocRec['lat_s'], LocRec['lon_e'], LocRec['lon_w'] = lat, lat, lon, lon
    con = cb.Contribution(output_dir_path, read_tables=[])
    con.add_magic_table_from_data(dtype='measurements', data=MeasRecs)
    con.add_magic_table_from_data(dtype='specimens', data=SpecRecs)
    con.add_magic_table_from_data(dtype='samples', data=SampRecs)
    con.add_magic_table_from_data(dtype='sites', data=SiteRecs)
    con.add_magic_table_from_data(dtype='locations', data=[LocRec])
    con.write_table_to_file('measurements', custom_name=meas_file)
    con.write_table_to_file('specimens', custom_name=spec_file)
    con.write_table_to_file('samples', custom_name=samp_file)
    con.write_table_to_file('sites', custom_name=site_file)
    con.write_table_to_file('locations', custom_name=loc_file)
    return True, os.path.join(output_dir_path, meas_file)


def _2g_tab_average_repeats(records):
    """
    Average consecutive measurement records of one specimen with the same
    treatment as a vector mean (for noave=False).

    Parameters
    ----------
    records : list of dicts
        measurement records of one specimen, with method_codes holding the
        treatment code only, and dir_dec, dir_inc and magn_moment

    Returns
    ---------
    list of dicts : the records, with each run of repeats replaced by one
        record with the mean direction and moment, a description and
        averaged=True (for the DE-VM method code)
    """
    def step_key(rec):
        return rec['method_codes'], rec['treat_temp'], rec['treat_ac_field']
    out, k = [], 0
    while k < len(records):
        j = k
        while j + 1 < len(records) and step_key(records[j + 1]) == step_key(records[k]):
            j += 1
        if j == k:
            out.append(records[k])
        else:
            group = records[k:j + 1]
            vectors = [pmag.dir2cart([float(r['dir_dec']), float(r['dir_inc']), float(r['magn_moment'])])
                       for r in group]
            dec, inc, moment = pmag.cart2dir(np.mean(vectors, axis=0))
            rec = dict(group[0])
            notes = ['mean of {} measurements'.format(len(group))] + [
                r['description'] for r in group if r.get('description')]
            rec.update(dir_dec='%.2f' % (dec), dir_inc='%.2f' % (inc), magn_moment='%.4e' % (moment),
                       description='; '.join(notes), averaged=True)
            out.append(rec)
        k = j + 1
    return out









# AGM magic conversion






def agm(agm_file, dir_path=".", input_dir_path="",
        meas_outfile="", spec_outfile="", samp_outfile="",
        site_outfile="", loc_outfile="", spec_infile="",
        samp_infile="", site_infile="",
        specimen="", specnum=0, samp_con="1", location="unknown",
        instrument="", bak=False, syn=False, syntype="",
        units="cgs", fmt='new', user='',phi='0',theta='0'):
    """
    Convert AGM format file to MagIC file(s)

    Parameters
    ----------
    agm_file : str
        input file name
    dir_path : str
        working directory, default "."
    input_dir_path : str
        input file directory IF different from dir_path, default ""
    meas_outfile : str
        output measurement file name, default ""
        (default output is SPECNAME.magic)
    spec_outfile : str
        output specimen file name, default ""
        (default output is SPEC_specimens.txt)
    samp_outfile: str
        output sample file name, default ""
        (default output is SPEC_samples.txt)
    site_outfile : str
        output site file name, default ""
        (default output is SPEC_sites.txt)
    loc_outfile : str
        output location file name, default ""
        (default output is SPEC_locations.txt)
    samp_infile : str
        existing sample infile (not required), default ""
    site_infile : str
        existing site infile (not required), default ""
    specimen : str
        specimen name, default ""
        (default is to take base of input file name, e.g. SPEC.agm)
    specnum : int
        number of characters to designate a specimen, default 0
    samp_con : str
        sample/site naming convention, default '1', see info below
    location : str
        location name, default "unknown"
    instrument : str
        instrument name, default ""
    bak : bool
       IRM backfield curve, default False. A file in the new MicroMag
       format names its curve on its second line ("Remanence curves:  IRM"
       or "Remanence curves:  DCD"), and is read as that curve: IRM
       acquisition (LP-IRM) or DC demagnetization (LP-IRM-DCD). The remanence column of the file
       is written as magn_moment (in 2900 ASCII files the third column; the
       second is the moment measured in the back field)
    syn : bool
       synthetic, default False
    syntype : str
       synthetic type, default ""
    units : str
       units, ['cgs','SI']  default "cgs". The moments of a 2900 ASCII file in
       cgs are emu or microemu, as the moment range in its header shows
    phi : str
       phi, orientation of applied field to sample ,default='0'
    theta : str
       theta, orientation of applied field to sample ,default='0'
    fmt: str
        input format, options: ('new', 'old', 'xy', default 'new');
        unless 'xy' is given, the format is set from the file: 'old' for
        files that start with "Model 2900 ASCII Data File", 'new' otherwise
    user : user name

    Returns
    ---------
    Tuple : (True or False indicating if conversion was successful, meas_file name written)

    Info
    --------
    Sample naming convention:
        [1] XXXXY: where XXXX is an arbitrary length site designation and Y
            is the single character sample designation.  e.g., TG001a is the
            first sample from site TG001.    [default]
        [2] XXXX-YY: YY sample from site XXXX (XXX, YY of arbitrary length)
        [3] XXXX.YY: YY sample from site XXXX (XXX, YY of arbitrary length)
        [4-Z] XXXX[YYY]:  YYY is sample designation with Z characters from site XXX
        [5] site name = sample name
        [6] site name entered in site_name column in the orient.txt format input file  -- NOT CURRENTLY SUPPORTED
        [7-Z] [XXX]YYY:  XXX is site designation with Z characters from samples  XXXYYY


    """
    # initialize some stuff
    citations = 'This study'
    meth = "LP-HYS"
    version_num = pmag.get_version()
    Samps, Sites = [], []
    #noave = 1

    # get args
    input_dir_path, output_dir_path = pmag.fix_directories(input_dir_path, dir_path)
    specnum = - int(specnum)
    if not specimen:
        # grab the specimen name from the input file name (without its folder)
        specimen = os.path.basename(agm_file).split('.')[0]
    if not meas_outfile:
        meas_outfile = specimen + '.magic'
    if not spec_outfile:
        spec_outfile = specimen + '_specimens.txt'
    if not samp_outfile:
        samp_file = specimen + '_samples.txt'
    if not site_outfile:
        site_file = specimen + '_sites.txt'
    if not loc_outfile:
        loc_outfile = specimen + '_locations.txt'
    if bak:
        meth = "LP-IRM-DCD"
        output = output_dir_path + "/irm.magic"
    samp_con, Z, message = pmag.parse_samp_con(samp_con)
    if message:
        print(message)
        return False, message

    # read stuff in
    if site_infile:
        Sites, file_type = pmag.magic_read(site_infile)
    if samp_infile:
        Samps, file_type = pmag.magic_read(samp_infile)
    if spec_infile:
        Specs, file_type = pmag.magic_read(spec_infile)
    if agm_file:
        agm_file = pmag.resolve_file_name(agm_file, input_dir_path)
        Data = pmag.open_file(agm_file)
        if not Data:
            print("you must provide a valid agm_file")
            return False, "you must provide a valid agm_file"
    if not agm_file:
        print(__doc__)
        print("agm_file field is required option")
        return False, "agm_file field is required option"
    if fmt != 'xy':
        # the old MicroMag 2900 ASCII files start with "Model 2900 ASCII Data File"
        if "ASCII" in Data[0]:
            fmt = 'old'
        else:
            fmt = 'new'
    # column of the moment written to magn_moment: for a back-field curve the
    # remanence (measured after the field is switched off), not the moment in the field
    moment_col = 1
    measnum, start, end = 1, 0, 0
    microemu = False
    if fmt == 'new':  # new Micromag formatted file
        end = 2
        # the second line names a remanence curve: "Remanence curves:  IRM" for IRM
        # acquisition, "Remanence curves:  DCD" for DC demagnetization (back field); such a
        # file is read as that curve, whatever bak says
        curve = Data[1].strip() if len(Data) > 1 else ''
        if curve.startswith('Remanence curves:'):
            curve_types = curve.split(':', 1)[1].split()
            if curve_types == ['IRM']:
                meth = "LP-IRM"
            elif curve_types == ['DCD']:
                meth = "LP-IRM-DCD"
            else:
                # a file with both curves has columns that this reader does not separate
                print('-W- {}: "{}" is not a single IRM or DCD curve; read as {}'.format(
                    agm_file, curve, meth))
        for skip in range(len(Data)):
            line = Data[skip]
            rec = line.strip('\n').strip('\r').split()
            if 'Units' in line:
                units = rec[-1]
            if 'Orientation' in line:
                phi = rec[-1]
            if "Raw" in rec:
                start = skip + 2
            if ("Field" in rec) and (("Moment" in rec) or ("Remanence" in rec)) and (not start):
                start = skip + 2
                if meth in ("LP-IRM-DCD", "LP-IRM"):
                    if "Remanence" in rec:
                        moment_col = rec.index("Remanence")
                    else:
                        print('-W- {}: remanence curve without a Remanence column; '
                              'the moment column is written as the remanence'.format(agm_file))
                break
    elif fmt == 'old':
        start = 2
        end = 1
        # a back-field (.irm) line of the 2900 ASCII format is field, moment
        # in the field and remanence; a hysteresis (.agm) line is field and moment
        if meth == "LP-IRM-DCD":
            moment_col = 2
        elif len(Data) > start and len(Data[start].split(',')) == 3:
            print('-W- {}: the data have a third (remanence) column, as in back-field files; '
                  'use bak=True to convert a back-field curve'.format(agm_file))
        # some of these files are in microemu and the rest in emu. The header
        # gives the moment range the instrument was set to, in the unit of the
        # file (0.05 emu is 5.0E-02 or 5.0E+04), and the instrument measures no
        # more than 5 emu
        header = Data[0].split(',')
        try:
            microemu = units == 'cgs' and float(header[14]) > 5
        except (IndexError, ValueError):
            microemu = False
        if microemu:
            print('-I- {}: moments are in microemu (range {:g} in the header)'.format(
                agm_file, float(header[14])))

    MeasRecs, SpecRecs, SampRecs, SiteRecs, LocRecs = [], [], [], [], []
    version_num = pmag.get_version()

    ##################################
    # parse data
    stop = len(Data) - end
    for line in Data[start:stop]:  # skip header stuff
        if 'T' in line: #some file formats end up with the first line is off by one. This skips the line
            continue   
        MeasRec, SpecRec, SampRec, SiteRec, LocRec = {}, {}, {}, {}, {}
        # take care of some paper work
        if not syn:
            MeasRec["specimen"] = specimen
            if specnum != 0:
                sample = specimen[:specnum]
            else:
                sample = specimen
            if samp_infile and Samps:  # if samp_infile was provided AND yielded sample data
                samp = pmag.get_dictitem(Samps, 'sample', sample, 'T')
                if len(samp) > 0:
                    site = samp[0]["site"]
                else:
                    site = ''
            if site_infile and Sites:  # if samp_infile was provided AND yielded sample data
                sites = pmag.get_dictitem(Sites, 'sample', sample, 'T')
                if len(sites) > 0:
                    site = sites[0]["site"]
                else:
                    site = ''
            else:
                site = pmag.parse_site(sample, samp_con, Z)
            if location != '' and location not in [x['location'] if 'location' in list(x.keys()) else '' for x in LocRecs]:
                LocRec['location'] = location
                LocRecs.append(LocRec)
            if site != '' and site not in [x['site'] if 'site' in list(x.keys()) else '' for x in SiteRecs]:
                SiteRec['location'] = location
                SiteRec['site'] = site
                SiteRecs.append(SiteRec)
            if sample != '' and sample not in [x['sample'] if 'sample' in list(x.keys()) else '' for x in SampRecs]:
                SampRec['site'] = site
                SampRec['sample'] = sample
                SampRecs.append(SampRec)
            if specimen != '' and specimen not in [x['specimen'] if 'specimen' in list(x.keys()) else '' for x in SpecRecs]:
                SpecRec["specimen"] = specimen
                SpecRec['sample'] = sample
                SpecRecs.append(SpecRec)
        else:
            SampRec["material_type"] = syntype
            MeasRec["specimen"] = specimen
            MeasRec["user"] = user
            if specnum != 0:
                sample = specimen[:specnum]
            else:
                sample = specimen
            site = pmag.parse_site(sample, samp_con, Z)
            if location != '' and location not in [x['location'] if 'location' in list(x.keys()) else '' for x in LocRecs]:
                LocRec['location'] = location
                LocRecs.append(LocRec)
            if site != '' and site not in [x['site'] if 'site' in list(x.keys()) else '' for x in SiteRecs]:
                SiteRec['location'] = location
                SiteRec['site'] = site
                SiteRecs.append(SiteRec)
            if sample != '' and sample not in [x['sample'] if 'sample' in list(x.keys()) else '' for x in SampRecs]:
                SampRec['site'] = site
                SampRec['sample'] = sample
                SampRecs.append(SampRec)
            if specimen != '' and specimen not in [x['specimen'] if 'specimen' in list(x.keys()) else '' for x in SpecRecs]:
                SpecRec["specimen"] = specimen
                SpecRec['sample'] = sample
                SpecRecs.append(SpecRec)
        MeasRec['instrument_codes'] = instrument
        MeasRec['method_codes'] = meth
        if phi!='0':
            MeasRec["treat_dc_field_phi"] = phi
        if theta!='0':
            MeasRec["treat_dc_field_theta"] = theta
        MeasRec['experiment'] = specimen + ':' + meth
        if fmt == 'xy':
            rec = list(line.strip('\n').split())
        else:
            rec = list(line.strip('\n').strip('\r').split(','))
        if rec[0] != "":
            if units == 'cgs':
                field = float(rec[0]) * 1e-4  # convert from oe to tesla
            else:
                field = float(rec[0])  # field in tesla
            if meth == "LP-HYS":
                MeasRec['meas_field_dc'] = '%10.3e' % (field)
                MeasRec['treat_dc_field'] = '0'
            else:
                MeasRec['meas_field_dc'] = '0'
                MeasRec['treat_dc_field'] = '%10.3e' % (field)
            if len(rec) <= moment_col or not rec[moment_col].strip():
                message = '{}: no moment in column {} of line: {}'.format(
                    agm_file, moment_col + 1, line.strip())
                print('-E- ' + message)
                return False, message
            moment = rec[moment_col]
            if units == 'cgs':
                # convert from emu (or microemu) to Am^2
                MeasRec['magn_moment'] = '%10.3e' % (
                    float(moment) * (1e-9 if microemu else 1e-3))
            else:
                MeasRec['magn_moment'] = '%10.3e' % (float(moment))  # Am^2
            MeasRec['treat_temp'] = '273'  # temp in kelvin
            MeasRec['meas_temp'] = '273'  # temp in kelvin
            MeasRec['quality'] = 'g'
            MeasRec['standard'] = 'u'
            MeasRec['treat_step_num'] = '%i' % (measnum)
            MeasRec['measurement'] = specimen + ":" + meth + '%i' % (measnum)
            measnum += 1
            MeasRec['software_packages'] = version_num
            MeasRec['description'] = ""
            MeasRecs.append(MeasRec)
    # we have to relabel LP-HYS method codes.  initial loop is LP-IMT, minor
    # loops are LP-M  - do this in measurements_methods function
    if meth == 'LP-HYS':
        recnum = 0
        while recnum + 1 < len(MeasRecs) and float(MeasRecs[recnum]['meas_field_dc']) < float(MeasRecs[recnum + 1]['meas_field_dc']):  # this is LP-IMAG
            MeasRecs[recnum]['method_codes'] = 'LP-IMAG'
            MeasRecs[recnum]['experiment'] = MeasRecs[recnum]['specimen'] + \
                ":" + 'LP-IMAG'
            recnum += 1
#
    _fill_required_codes(SpecRecs, SampRecs, MeasRecs, citations)
    con = cb.Contribution(output_dir_path, read_tables=[])

    # create MagIC tables
    con.add_magic_table_from_data(dtype='specimens', data=SpecRecs)
    con.add_magic_table_from_data(dtype='samples', data=SampRecs)
    con.add_magic_table_from_data(dtype='sites', data=SiteRecs)
    con.add_magic_table_from_data(dtype='locations', data=LocRecs)
    # MeasOuts=pmag.measurements_methods3(MeasRecs,noave)
    con.add_magic_table_from_data(dtype='measurements', data=MeasRecs)
    # write MagIC tables to file
    con.write_table_to_file('specimens', custom_name=spec_outfile)
    con.write_table_to_file('samples', custom_name=samp_outfile)
    con.write_table_to_file('sites', custom_name=site_outfile)
    con.write_table_to_file('locations', custom_name=loc_outfile)
    con.write_table_to_file('measurements', custom_name=meas_outfile)

    return True, meas_outfile

# BGC_magic conversion


def bgc(mag_file, dir_path=".", input_dir_path="",
        meas_file='measurements.txt', spec_file='specimens.txt', samp_file='samples.txt',
        site_file='sites.txt', loc_file='locations.txt', append=False,
        location="unknown", site="", samp_con='1', specnum=0,
        meth_code="LP-NO", volume=12, user="", timezone='US/Pacific', noave=False):

    """
    Convert BGC format file to MagIC file(s)

    Parameters
    ----------
    mag_file : str
        input file name
    dir_path : str
        working directory, default "."
    input_dir_path : str
        input file directory IF different from dir_path, default ""
    meas_file : str
        output measurement file name, default "measurements.txt"
    spec_file : str
        output specimen file name, default "specimens.txt"
    samp_file: str
        output sample file name, default "samples.txt"
    site_file : str
        output site file name, default "sites.txt"
    loc_file : str
        output location file name, default "locations.txt"
    append : bool
        append output files to existing files instead of overwrite, default False
    location : str
        location name, default "unknown"
    site : str
        site name, default ""
    samp_con : str
        sample/site naming convention, default '1', see info below
    specnum : int
        number of characters to designate a specimen, default 0
    meth_code : str
        orientation method codes, default "LP-NO"
        e.g. [SO-MAG, SO-SUN, SO-SIGHT, ...]
    volume : float
        volume in ccs, default 12.
    user : str
        user name, default ""
    timezone : str
        timezone in pytz library format, default "US/Pacific"
        list of timezones can be found at http://pytz.sourceforge.net/
    noave : bool
       do not average duplicate measurements, default False (so by default, DO average)

    Returns
    ---------
    Tuple : (True or False indicating if conversion was successful, meas_file name written)

    Info
    --------
    Sample orientation: the sample azimuth is the header's azimuth plus its local
    declination ("Lcl Dcl", also written to azimuth_dec_correction), and the sample
    dip is minus the header's hade. With these, the converted measurements reproduce
    the geographic directions the file stores (MGD, MGI).

    Sample naming convention:
        [1] XXXXY: where XXXX is an arbitrary length site designation and Y
            is the single character sample designation.  e.g., TG001a is the
            first sample from site TG001.    [default]
        [2] XXXX-YY: YY sample from site XXXX (XXX, YY of arbitrary length)
        [3] XXXX.YY: YY sample from site XXXX (XXX, YY of arbitrary length)
        [4-Z] XXXX[YYY]:  YYY is sample designation with Z characters from site XXX
        [5] site name same as sample
        [6] site is entered under a separate column -- NOT CURRENTLY SUPPORTED
        [7-Z] [XXXX]YYY:  XXXX is site designation with Z characters with sample name XXXXYYYY

    """

    version_num = pmag.get_version()
    input_dir_path, output_dir_path = pmag.fix_directories(input_dir_path, dir_path)
    samp_con = str(samp_con)
    specnum = - int(specnum)
    volume *= 1e-6  # convert cc to m^3

    samp_con, Z, message = pmag.parse_samp_con(samp_con)
    if message:
        print(message)
        return False, message

    # format variables
    mag_file = os.path.join(input_dir_path, mag_file)
    if not os.path.isfile(mag_file):
        print("%s is not a BGC file" % mag_file)
        return False, 'You must provide a BCG format file'

    # Open up the BGC file and read the header information
    print('mag_file in bgc_magic', mag_file)
    pre_data = open(mag_file, 'r')
    line = pre_data.readline()
    line_items = line.split(' ')
    specimen = line_items[2]
    specimen = specimen.replace('\n', '')
    line = pre_data.readline()
    line = pre_data.readline()
    line_items = line.split('\t')
    # the values are Lcl Dcl, Azimuth, Hade, Dip Dir, Bed Dir, Longitude, Latitude,
    # Volume, #Runs, Lcl Inc (AutoCore2 files leave "Hade" out of the names line,
    # but not out of the values)
    declination = float(line_items[0])
    # the azimuth is magnetic: add the local declination; the hade is the angle of the
    # drill direction from vertical, so the X axis dips -hade (Pomeroy convention)
    azimuth = (float(line_items[1]) + declination) % 360
    dip = 0. - float(line_items[2])
    if declination != 0:
        meth_code = meth_code + ":SO-CMD-NORTH" if meth_code else "SO-CMD-NORTH"
    bed_dip = line_items[3]
    sample_bed_azimuth = line_items[4]
    lon, lat = line_items[5].strip(), line_items[6].strip()
    if lon:
        lon = '%.6f' % (float(lon) % 360)
    if lat:
        lat = '%.6f' % float(lat)
    tmp_volume = float(line_items[7])
    if tmp_volume != 0.0:
        volume = tmp_volume * 1e-6
    pre_data.close()

    data = pd.read_csv(mag_file, sep='\t', header=3, index_col=False)

    cart = np.array([data['X'], data['Y'], data['Z']]).transpose()
    direction = pmag.cart2dir(cart).transpose()

    data['dir_dec'] = direction[0]
    data['dir_inc'] = direction[1]
    # the data are in EMU - this converts to Am^2
    data['magn_moment'] = direction[2] / 1000
    data['magn_volume'] = (direction[2] / 1000) / \
        volume  # EMU  - data converted to A/m

    # Configure the magic_measurements table
    MeasRecs, SpecRecs, SampRecs, SiteRecs, LocRecs = [], [], [], [], []
    for rowNum, row in data.iterrows():
        MeasRec, SpecRec, SampRec, SiteRec, LocRec = {}, {}, {}, {}, {}

        if specnum != 0:
            sample = specimen[:specnum]
        else:
            sample = specimen
        if site == '':
            site = pmag.parse_site(sample, samp_con, Z)

        if specimen != "" and specimen not in [x['specimen'] if 'specimen' in list(x.keys()) else "" for x in SpecRecs]:
            SpecRec['specimen'] = specimen
            SpecRec['sample'] = sample
            SpecRec['volume'] = volume
            SpecRec['analysts'] = user
            SpecRec['citations'] = 'This study'
            SpecRecs.append(SpecRec)
        if sample != "" and sample not in [x['sample'] if 'sample' in list(x.keys()) else "" for x in SampRecs]:
            SampRec['sample'] = sample
            SampRec['site'] = site
            SampRec['azimuth'] = azimuth
            SampRec['dip'] = dip
            SampRec['azimuth_dec_correction'] = declination
            SampRec['bed_dip_direction'] = sample_bed_azimuth
            SampRec['bed_dip'] = bed_dip
            SampRec['method_codes'] = meth_code
            SampRec['analysts'] = user
            SampRec['citations'] = 'This study'
            SampRecs.append(SampRec)
        if site != "" and site not in [x['site'] if 'site' in list(x.keys()) else "" for x in SiteRecs]:
            SiteRec['site'] = site
            SiteRec['location'] = location
            SiteRec['lat'] = lat
            SiteRec['lon'] = lon
            SiteRec['analysts'] = user
            SiteRec['citations'] = 'This study'
            SiteRecs.append(SiteRec)
        if location != "" and location not in [x['location'] if 'location' in list(x.keys()) else "" for x in LocRecs]:
            LocRec['location'] = location
            LocRec['analysts'] = user
            LocRec['citations'] = 'This study'
            LocRec['lat_n'] = lat
            LocRec['lon_e'] = lon
            LocRec['lat_s'] = lat
            LocRec['lon_w'] = lon
            LocRecs.append(LocRec)

        MeasRec['description'] = 'Date: ' + \
            str(row['Date']) + ' Time: ' + str(row['Time'])
        if '.' in row['Date']:
            datelist = row['Date'].split('.')
        elif '/' in row['Date']:
            datelist = row['Date'].split('/')
        elif '-' in row['Date']:
            datelist = row['Date'].split('-')
        else:
            print(
                "unrecognized date formatting on one of the measurement entries for specimen %s" % specimen)
            datelist = ['', '', '']
        if ':' in row['Time']:
            timelist = row['Time'].split(':')
        else:
            print(
                "unrecognized time formatting on one of the measurement entries for specimen %s" % specimen)
            timelist = ['', '', '']
        datelist[2] = '19' + \
            datelist[2] if len(datelist[2]) <= 2 else datelist[2]
        dt = ":".join([datelist[1], datelist[0], datelist[2],
                       timelist[0], timelist[1], timelist[2]])
        local = pytz.timezone(timezone)
        naive = datetime.datetime.strptime(dt, "%m:%d:%Y:%H:%M:%S")
        local_dt = local.localize(naive, is_dst=None)
        utc_dt = local_dt.astimezone(pytz.utc)
        timestamp = utc_dt.strftime("%Y-%m-%dT%H:%M:%S")+"Z"
        MeasRec["timestamp"] = timestamp
        MeasRec["citations"] = "This study"
        MeasRec['software_packages'] = version_num
        MeasRec["treat_temp"] = '%8.3e' % (273)  # room temp in kelvin
        MeasRec["meas_temp"] = '%8.3e' % (273)  # room temp in kelvin
        MeasRec["quality"] = 'g'
        MeasRec["standard"] = 'u'
        MeasRec["treat_step_num"] = rowNum
        MeasRec["specimen"] = specimen
        MeasRec["treat_ac_field"] = '0'
        if row['DM Val'] == '0':
            meas_type = "LT-NO"
        elif int(row['DM Type']) > 0.0:
            meas_type = "LT-AF-Z"
            treat = float(row['DM Val'])
            MeasRec["treat_ac_field"] = '%8.3e' % (
                treat*1e-3)  # convert from mT to tesla
        elif int(row['DM Type']) == -1:
            meas_type = "LT-T-Z"
            treat = float(row['DM Val'])
            MeasRec["treat_temp"] = '%8.3e' % (treat+273.)  # temp in kelvin
        else:
            print("measurement type unknown:",
                  row['DM Type'], " in row ", rowNum)
        MeasRec["magn_moment"] = str(row['magn_moment'])
        MeasRec["magn_volume"] = str(row['magn_volume'])
        MeasRec["dir_dec"] = str(row['dir_dec'])
        MeasRec["dir_inc"] = str(row['dir_inc'])
        MeasRec['method_codes'] = meas_type
        MeasRec['dir_csd'] = '0.0'  # added due to magic.write error
        MeasRec['meas_n_orient'] = '1'  # added due to magic.write error
        MeasRecs.append(MeasRec.copy())

    MeasOuts = pmag.measurements_methods3(MeasRecs, noave)
    _fill_required_codes(SpecRecs, SampRecs, MeasOuts)
    con = cb.Contribution(output_dir_path, read_tables=[])

    con.add_magic_table_from_data(dtype='specimens', data=SpecRecs)
    con.add_magic_table_from_data(dtype='samples', data=SampRecs)
    con.add_magic_table_from_data(dtype='sites', data=SiteRecs)
    con.add_magic_table_from_data(dtype='locations', data=LocRecs)
    con.add_magic_table_from_data(dtype='measurements', data=MeasOuts)

    con.write_table_to_file('specimens', custom_name=spec_file, append=append)
    con.write_table_to_file('samples', custom_name=samp_file, append=append)
    con.write_table_to_file('sites', custom_name=site_file, append=append)
    con.write_table_to_file('locations', custom_name=loc_file, append=append)
    meas_file = con.write_table_to_file(
        'measurements', custom_name=meas_file, append=append)

    return True, meas_file


### CIT_magic conversion

def _cit_lsq_index(character):
    """
    Position (0 for the first) of a measurement in a PaleoMag .LSQ file, from
    its letter: A-Z for the first 26 measurements, then a-z and the characters
    that follow z (the 53rd is {, the 85th the character of code 155).
    """
    code = ord(character)
    if 65 <= code <= 90:
        return code - 65
    if 97 <= code <= 255:
        return code - 71
    raise ValueError('{!r} is not a measurement letter'.format(character))


def _cit_lsq_steps(letters, n_points):
    """
    Positions (0 for the first measurement of the specimen file) of the
    measurements a PaleoMag fit uses.

    Parameters
    ----------
    letters : str
        the letters of the .LSQ file, single measurements and ranges (F-IK is
        F to I, and K); PaleoMag keeps 7 characters, so a list can end in a
        range cut after its hyphen (J-LORU-), which runs on for as many
        measurements as n_points still needs
    n_points : int
        the number of measurements the file gives for the fit, written with two
        digits (103 is written 03)

    Returns
    -------
    list of int

    Raises
    ------
    ValueError
        if the letters cannot be read, or do not give n_points measurements
    """
    indices, k = [], 0
    while k < len(letters):
        start = _cit_lsq_index(letters[k])
        if k + 1 < len(letters) and letters[k + 1] == '-':
            if k + 2 < len(letters):
                end = _cit_lsq_index(letters[k + 2])
                if end < start:
                    raise ValueError('range {} runs backwards'.format(letters[k:k + 3]))
                indices.extend(range(start, end + 1))
                k += 3
            else:
                remaining = n_points - len(indices)
                if remaining < 2:
                    raise ValueError('{} is cut short and does not say where its last range ends'.format(letters))
                indices.extend(range(start, start + remaining))
                k += 2
        else:
            indices.append(start)
            k += 1
    if len(indices) != n_points and not (n_points < 100 and len(indices) % 100 == n_points):
        raise ValueError('{} gives {} measurements, not the {} of the file'.format(letters, len(indices), n_points))
    return indices


def _cit_lsq_read(lsq_file):
    """
    Fits of a PaleoMag .LSQ file (Jones, 2002), as described in the PaleoMag
    documentation of its file formats (data_files/convert_2_magic/cit_magic):
    columns 1-14 the specimen, 15 the fit type (L line, P plane, C circle),
    18-20 the fit name, then the geographic and the tilt-corrected
    declination and inclination, from column 46 the letters of the
    measurements used (up to 7 characters), the number of measurements and
    the MAD. Lines whose fields are separated by tabs are read field by field.

    Returns
    -------
    fits : list of dict
        specimen, type, name, geo (dec, inc), tilt (dec, inc), letters,
        n (the number of measurements, from the letters), mad, steps
        (positions of the measurements used), line (the line of the file)
    problems : list of str
        lines that could not be read, with the reason
    """
    with open(lsq_file, 'rb') as f:
        raw = f.read()
    try:
        text = raw.decode('utf-8')
    except UnicodeDecodeError:
        text = raw.decode('latin-1')
    fits, problems = [], []
    for line in re.split(r'\r\n|\r|\n', text):
        if not line.strip() or line.startswith('#'):
            continue
        try:
            if '\t' in line:
                fields = [field.strip() for field in line.split('\t')]
                if fields[0].lower() == 'specimen':
                    continue
                specimen, fit_type, name = fields[0], fields[1], fields[2]
                directions = fields[3:7]
                letters, n_points, mad = fields[7], fields[8], fields[9]
            else:
                specimen, fit_type, name = line[:14].strip(' '), line[14:15], line[17:20].strip(' ')
                directions = line[20:44].split()
                letters, n_points, mad = line[45:52].strip(' '), line[52:54], line[54:60]
            if fit_type not in ('L', 'P', 'C'):
                raise ValueError('fit type {!r} is not L, P or C'.format(fit_type))
            dec_geo, inc_geo, dec_tilt, inc_tilt = [float(value) for value in directions]
            n_points, mad = int(n_points), float(mad)
            steps = _cit_lsq_steps(letters, n_points)
        except (ValueError, IndexError) as ex:
            problems.append('{} ({})'.format(line.strip(), ex))
            continue
        fits.append({'specimen': specimen, 'type': fit_type, 'name': name, 'geo': (dec_geo, inc_geo),
                     'tilt': (dec_tilt, inc_tilt), 'letters': letters, 'n': len(steps), 'mad': mad,
                     'steps': steps, 'line': line.strip()})
    return fits, problems


def _geographic_to_specimen(dec, inc, azimuth, dip):
    """A geographic direction in specimen coordinates: the inverse of pmag.dogeo."""
    x = pmag.dir2cart([dec, inc, 1.])
    axes = [pmag.dir2cart([azimuth, dip, 1.]), pmag.dir2cart([azimuth + 90., 0., 1.]),
            pmag.dir2cart([azimuth - 180., 90. - dip, 1.])]
    return pmag.cart2dir([np.dot(axis, x) for axis in axes])[:2]


def _cit_lsq_calculation(fit, measurements, specimen_direction, mad_tolerance=0.11, weak_sense=10.):
    """
    The calculation that gives a PaleoMag fit from its measurements, which the
    .LSQ file does not name, and the sense of a line.

    A line (L) is tried as a free line (DE-BFL), a line anchored to the origin
    (DE-BFL-A) and a free line with the origin as a point (DE-BFL-O), with
    pmag.domean (Kirschvink, 1980), as axes. A circle (C) is the plane through
    the origin of the unit vectors of the measurements (the pole of
    pmag.domean's DE-BFP). A plane (P) is checked as the plane of the vectors
    of the measurements, with their intensities, through the origin or their
    centre of mass.

    A line is always written from the origin toward the measurements, in the
    sense pmag.domean gives it: the sense whose dot product is positive with
    the vector sum of the measurements for an anchored line, and with the
    vector removed between the first and last measurements for a free or
    origin-including line. When PaleoMag stored the opposite sense, the line
    is reversed and the note says so. When that vector is within weak_sense
    degrees of perpendicular to the line (its component along the line less
    than cos(80) = 17% of its length), the note also says that the
    measurements only weakly define the sense, with the angle.

    Parameters
    ----------
    fit : dict from _cit_lsq_read
    measurements : list of [dec, inc, moment] in specimen coordinates, of the
        measurements the fit uses
    specimen_direction : (dec, inc) of the fit (the pole of a plane) in
        specimen coordinates

    A calculation reproduces the fit when its MAD is within mad_tolerance of
    the stored one (written to 0.1 degree) and its axis within 0.3 degrees, or
    2% of the MAD for scattered measurements, whose fits move more with the
    rounding of the file.

    Returns
    -------
    code, note, misfit, mad, reverse : the method code (DE-BFL if a line is
        not reproduced, or if a free line and another calculation both
        reproduce it); a note for the description, '' if the fit is reproduced
        as its code says in the sense stored; the angle between the stored and
        recalculated axes and the recalculated MAD, of the calculation
        reproduced or else the closest; True if the stored line is to be
        reversed
    """
    angle_tolerance = max(0.3, 0.02 * fit['mad'])

    def angle(direction):
        return pmag.angle(list(direction), list(specimen_direction))[0]

    results = []
    if fit['type'] == 'L':
        block = [[k, dec, inc, moment, 1, 'g'] for k, (dec, inc, moment) in enumerate(measurements)]
        for code in ('DE-BFL', 'DE-BFL-A', 'DE-BFL-O'):
            mpars = pmag.domean(block, 0, len(block) - 1, code)
            misfit = angle([mpars['specimen_dec'], mpars['specimen_inc']])
            results.append((code, min(misfit, 180. - misfit), float(mpars['specimen_mad'])))
    elif fit['type'] == 'C':
        block = [[k, dec, inc, 1., 1, 'g'] for k, (dec, inc, moment) in enumerate(measurements)]
        mpars = pmag.domean(block, 0, len(block) - 1, 'DE-BFP')
        misfit = angle([mpars['specimen_dec'], mpars['specimen_inc']])
        results.append(('DE-BFP', min(misfit, 180. - misfit), float(mpars['specimen_mad'])))
    else:
        vectors = pmag.dir2cart(np.array(measurements, dtype=float))
        for name, centred in (('origin', False), ('centre', True)):
            points = vectors - vectors.mean(axis=0) if centred else vectors
            values, axes = np.linalg.eigh(np.dot(points.T, points))
            pole = pmag.cart2dir(axes[:, 0])[:2]
            mad = np.degrees(np.arctan(np.sqrt(values[0] / values[1] + values[0] / values[2])))
            misfit = angle(pole)
            results.append(('DE-BFP ' + name, min(misfit, 180. - misfit), mad))
    matches = [result for result in results if result[1] <= angle_tolerance and
               abs(result[2] - fit['mad']) <= mad_tolerance]
    names = [match[0] for match in matches]
    if fit['type'] == 'L':
        if 'DE-BFL' in names or not matches:
            closest = matches[names.index('DE-BFL')] if matches else min(results, key=lambda result: result[1])
            note = '' if matches else ('not reproduced from the measurements of the file by a free, anchored or '
                                       'origin-including line (closest: {}, {:.1f} degrees, MAD {:.1f} against '
                                       '{:.1f}); written as a free line').format(closest[0], closest[1], closest[2],
                                                                                  fit['mad'])
            code, misfit, mad = 'DE-BFL', closest[1], closest[2]
        else:
            note = ''
            code, misfit, mad = matches[0]
        # the sense of the line: from the origin toward the measurements, as pmag.domean gives it
        vectors = pmag.dir2cart(np.array(measurements, dtype=float))
        if code == 'DE-BFL-A':
            control, along = vectors.sum(axis=0), 'their vector sum'
        else:
            control, along = vectors[0] - vectors[-1], 'the vector removed between the first and last of them'
        sense = angle(pmag.cart2dir(control)[:2]) if np.any(control) else 90.
        reverse = sense > 90.
        sense_notes = []
        if reverse:
            sense_notes.append('PaleoMag stored the opposite sense; written from the origin toward the '
                               'measurements (along {})'.format(along))
        if abs(sense - 90.) <= weak_sense:
            sense_notes.append('the measurements only weakly define the sense of the line ({} is {:.1f} degrees '
                               'from it)'.format(along, min(sense, 180. - sense)))
        note = '; '.join(x for x in [note] + sense_notes if x)
        return code, note, misfit, mad, reverse
    code = 'DE-BFP'
    if fit['type'] == 'P':
        note = 'PaleoMag plane (P): the plane of the vectors of the measurements, with their intensities'
    else:
        note = ''
    if not matches:
        closest = min(results, key=lambda result: result[1])
        note = '; '.join(x for x in (note, 'not reproduced from the measurements of the file (closest pole '
                                           '{:.1f} degrees, MAD {:.1f} against {:.1f})'.format(
                                               closest[1], closest[2], fit['mad'])) if x)
        return code, note, closest[1], closest[2], False
    return code, note, matches[0][1], matches[0][2], False


def _cit_lsq_rows(lsq_file, line_records, specimen_info, user=""):
    """
    Specimen records of the fits of a PaleoMag .LSQ file whose specimens are
    in a CIT conversion, and the qualities of the measurements they leave out.

    Parameters
    ----------
    lsq_file : str
        path of the .LSQ file
    line_records : dict
        specimen name: list, for each measurement line of its file in order,
        the measurement record written for it (None for a line not converted)
    specimen_info : dict
        specimen name: (sample, azimuth, dip) of the samples table
    user : str
        analysts

    Returns
    -------
    rows : list of dict
        specimen records, one for each coordinate system of each fit
        (specimen, from the geographic direction and the orientation of the
        sample; geographic; tilt-corrected)
    messages : list of str
        warnings
    """
    fits, problems = _cit_lsq_read(lsq_file)
    file_name = os.path.basename(lsq_file)
    rows, messages, not_reproduced, left_out, reversed_lines, weak_sense = [], [], [], [], [], []
    if problems:
        messages.append('{} line(s) of {} not read: {}'.format(len(problems), file_name, '; '.join(problems[:3])))
    outside = sorted({fit['specimen'] for fit in fits if fit['specimen'] not in line_records})
    if outside:
        messages.append('{} has fits of {} specimen(s) that are not in this conversion: {}{}'.format(
            file_name, len(outside), ', '.join(outside[:5]), ', ...' if len(outside) > 5 else ''))
    used_of, skipped_of, names_of = {}, {}, {}
    for fit in fits:
        specimen = fit['specimen']
        if specimen not in line_records:
            continue
        records = line_records[specimen]
        if max(fit['steps']) >= len(records) or any(records[k] is None for k in fit['steps']):
            left_out.append('{} {} ({}: the file has {} measurement lines, {} converted)'.format(
                specimen, fit['name'], fit['letters'], len(records), sum(rec is not None for rec in records)))
            continue
        used = [records[k] for k in fit['steps']]
        sample, azimuth, dip = specimen_info[specimen]
        # the type of the steps (the NRM aside) gives the unit of the limits
        kinds = set()
        for rec in used:
            code = rec['method_codes']
            if code.startswith('LT-AF'):
                kinds.add('T')
            elif code.startswith('LT-T') or code.startswith('LT-PTRM'):
                kinds.add('K')
            elif code != 'LT-NO':
                kinds.add(code)
        FitRec = {'specimen': specimen, 'sample': sample, 'citations': 'This study', 'result_quality': 'g',
                  'software_packages': 'PaleoMag', 'dir_n_measurements': str(fit['n'])}
        if user:
            FitRec['analysts'] = user
        name = fit['name'] or 'fit'
        taken = names_of.setdefault(specimen, [])
        if name in taken or not fit['name']:
            number = 1 + sum(1 for other in taken if other == name or other.startswith(name + '_'))
            name = name if number == 1 and fit['name'] else '{}_{}'.format(name, number)
        taken.append(name)
        FitRec['dir_comp'] = name
        notes = ['PaleoMag fit {} {} of measurements {}'.format(fit['type'], fit['name'] or '(no name)',
                                                                   fit['letters'])]
        lab_code = ''
        if kinds == {'T'}:
            lab_code, unit, key = 'LP-DIR-AF', 'T', 'treat_ac_field'
        elif kinds == {'K'}:
            lab_code, unit, key = 'LP-DIR-T', 'K', 'treat_temp'
        else:
            unit = ''
            notes.append('the steps are of more than one type, so the limits are not written')
        if unit:
            FitRec['meas_step_min'] = used[0][key]
            FitRec['meas_step_max'] = used[-1][key]
            FitRec['meas_step_unit'] = unit
        specimen_direction = _geographic_to_specimen(fit['geo'][0], fit['geo'][1], azimuth, dip)
        measurements = [[float(rec['dir_dec']), float(rec['dir_inc']), float(rec['magn_moment'])] for rec in used]
        fit_code, note, misfit, mad, reverse = _cit_lsq_calculation(fit, measurements, specimen_direction)
        if note:
            notes.append(note)
        if 'not reproduced' in note:
            not_reproduced.append('{} {}'.format(specimen, name))
        directions = [specimen_direction, fit['geo'], fit['tilt']]
        if reverse:
            directions = [(dec + 180., -inc) for dec, inc in directions]
            reversed_lines.append('{} {}'.format(specimen, name))
        if 'only weakly define the sense' in note:
            weak_sense.append('{} {}'.format(specimen, name))
        FitRec['dir_mad_anc' if fit_code == 'DE-BFL-A' else 'dir_mad_free'] = '%.1f' % fit['mad']
        FitRec['description'] = '; '.join(notes)
        # measurements between the first and last of a fit that it leaves out
        steps = fit['steps']
        used_of.setdefault(specimen, set()).update(steps)
        skipped_of.setdefault(specimen, set()).update(
            k for k in range(min(steps), max(steps) + 1) if k not in steps)
        for tilt_correction, (dec, inc), coordinate_code in zip((-1, 0, 100), directions,
                                                                ('DA-DIR', 'DA-DIR-GEO', 'DA-DIR-TILT')):
            SpecRec = dict(FitRec)
            SpecRec['dir_dec'] = '%7.1f' % (dec % 360.)
            SpecRec['dir_inc'] = '%7.1f' % inc
            SpecRec['dir_tilt_correction'] = str(tilt_correction)
            SpecRec['method_codes'] = ':'.join(code for code in (fit_code, lab_code, coordinate_code) if code)
            rows.append(SpecRec)
    conflicts = []
    for specimen, skipped in skipped_of.items():
        for k in sorted(skipped - used_of[specimen]):
            if line_records[specimen][k] is not None:
                line_records[specimen][k]['quality'] = 'b'
        if skipped & used_of[specimen]:
            conflicts.append(specimen)
    if left_out:
        messages.append('{} fit(s) of {} name measurements that are not among those converted, and are left '
                        'out: {}{}'.format(len(left_out), file_name, '; '.join(left_out[:3]),
                                           '; ...' if len(left_out) > 3 else ''))
    if not_reproduced:
        messages.append('{} fit(s) of {} are not reproduced from the measurements of the files (see their '
                        'descriptions): {}{}'.format(len(not_reproduced), file_name, ', '.join(not_reproduced[:5]),
                                                    ', ...' if len(not_reproduced) > 5 else ''))
    if reversed_lines:
        messages.append('{} line(s) of {} were stored by PaleoMag in the sense away from their measurements and '
                        'are written from the origin toward them: {}{}'.format(
                            len(reversed_lines), file_name, ', '.join(reversed_lines[:5]),
                            ', ...' if len(reversed_lines) > 5 else ''))
    if weak_sense:
        messages.append('{} line(s) of {} have a sense their measurements only weakly define (within 10 degrees '
                        'of perpendicular; see their descriptions): {}{}'.format(
                            len(weak_sense), file_name, ', '.join(weak_sense[:5]),
                            ', ...' if len(weak_sense) > 5 else ''))
    if conflicts:
        messages.append('{} specimen(s) have measurements that one fit leaves out and another uses; they are '
                        'kept good: {}'.format(len(conflicts), ', '.join(conflicts[:5])))
    return rows, messages


def cit(dir_path=".", input_dir_path="", magfile="", user="", meas_file="measurements.txt",
        spec_file="specimens.txt", samp_file="samples.txt",
        site_file="sites.txt", loc_file="locations.txt", locname="unknown",
        sitename="", sampname="", methods="", specnum=0, samp_con='3',
        norm='cc', noave=False, meas_n_orient='8',
        labfield=0, phi=None, theta=None, oersted=True, instrument="", lsq_file=""):
    """
    Converts CIT formatted Magnetometer data into MagIC format for Analysis and contribution to the MagIC database

    Parameters
    -----------
    dir_path : directory to output files to (default : current directory)
    input_dir_path : directory to input files (only needed if different from dir_path!)
    magfile : magnetometer file (.sam) to convert to MagIC (required)
    user : colon delimited list of analysts (default : "")
    meas_file : measurement file name to output (default : measurements.txt)
    spec_file : specimen file name to output (default : specimens.txt)
    samp_file : sample file name to output (default : samples.txt)
    site_file : site file name to output (default : site.txt)
    loc_file : location file name to output (default : locations.txt)
    locname : location name
    sitename : site name set by user instead of using samp_con
    sampname : sample name set by user instead of using samp_con
    methods : colon delimited list of sample orientation method codes. full list here (https://www2.earthref.org/MagIC/method-codes) (default : none; SO-CMD-NORTH is always added, e.g. SO-MAG:SO-SUN)
        SO-SUN is added (in place of SO-MAG) for a specimen whose file's first line says "sun compass"
    specnum : number of terminal characters that identify a specimen
    norm : unit of the volume or mass in the specimen files' header (options : cc, m3, g (or gm), kg) (default : cc)
        a volume/mass of exactly 1.0 is taken as "not normalized" (LP-NOMAG, no volume written)
    noave : average measurement data or not. False is average, True is don't average. (default : False)
    samp_con : sample naming convention options as follows:
        [1] XXXXY: where XXXX is an arbitrary length site designation and Y
            is the single character sample designation.  e.g., TG001a is the
            first sample from site TG001.    [default]
        [2] XXXX-YY: YY sample from site XXXX (XXX, YY of arbitrary length)
        [3] XXXX.YY: YY sample from site XXXX (XXX, YY of arbitrary length)
        [4-Z] XXXX[YYY]:  YYY is sample designation with Z characters from site XXX
        [5] site name = sample name
        [6] site name entered in sitename column in the orient.txt format input file  -- NOT CURRENTLY SUPPORTED
        [7-Z] [XXX]YYY:  XXX is site designation with Z characters from samples  XXXYYY
    meas_n_orient : Number of different orientations in measurement (default : 8)
    labfield : DC_FIELD in microTesla (default : 0)
    phi : DC_PHI in degrees, the declination of the lab field in specimen coordinates
        (default : None, inferred from the data: the mean direction of the pTRMs gained at
        the in-field steps, the nearest coordinate axis when within 15 degrees of it, with a
        warning; left blank when it cannot be inferred)
    theta : DC_THETA in degrees, its inclination (default : None, with phi)
    oersted : True if AF demag step values in the .sam file are recorded in cgs units
        (Gauss; numerically equivalent to Oersted); False if they are recorded in
        milliTesla (default : True, matching the standard CIT format convention where
        e.g. an AF step of 10 means 10 G = 1 mT).
    instrument : instrument code (e.g. LAB-instrument) written to instrument_codes of every
        measurement (default : "", left blank)
    lsq_file : PaleoMag .LSQ file of the fits of the specimens (default : "", none). Each fit
        is written to the specimens table in specimen, geographic and tilt-corrected
        coordinates, with the directions of the file (the specimen direction rotated back
        from the geographic one with the orientation of the sample), its MAD, the number of
        measurements and the first and last of them as limits. The file does not say
        whether a line (L) is free or anchored: each is recalculated from its measurements
        and written as the line (DE-BFL, DE-BFL-A or DE-BFL-O) that reproduces it, or as a
        free line with a note when none does. Lines are always written from the origin
        toward the measurements, as pmag.domean gives them (a line PaleoMag stored in the
        other sense is reversed with a note, and a note gives the angle when the
        measurements only weakly define the sense). Circles (C) and planes (P) are DE-BFP. The
        measurements between the first and last of a fit that it leaves out are written
        with quality b, so that the fit can be made again from the measurements. Fits of
        specimens not in the .sam file are left out with a warning.

    Returns
    -----------
    type - Tuple : (True or False indicating if conversion was successful, meas_file name written)
    """

    def get_dc_params(FIRST_GET_DC, specimen, treat_type, yn):
        """
        Prompts user for DC field data if not provided, just an encapsulation function for the above program and should not be used elsewhere.

        Parameters
        -----------
        FIRST_GET_DC : is this the first time you are asking for DC data?
        specimen : what specimen do you want DC data for?
        treat_type : what kind of step was it? PTM, Tail, in field, zero field?
        yn : is DC field constant or varrying? (y = constant, n = varrying)

        Returns
        -----------
        GET_DC_PARAMS : weather or not to rerun this function
        FIRST_GET_DC : same as above
        yn : same as above
        DC_FIELD : field strength in Tesla
        DC_PHI : field azimuth
        DC_THETA : field polar angle
        """
        if FIRST_GET_DC:
            yn = input(
                "Is the DC field used in this IZZI study constant or does it varry between specimen or step? (y=const) [y/N]: ")
            FIRST_GET_DC = False
        if "y" == yn:
            DC_FIELD, DC_PHI, DC_THETA = list(map(float, eval(input(
                "What DC field, Phi, and Theta was used for all steps? (float (in microTesla),float,float): "))))
            GET_DC_PARAMS = False
        else:
            DC_FIELD, DC_PHI, DC_THETA = list(map(float, eval(input(
                "What DC field, Phi, and Theta was used for specimen %s and step %s? (float (in microTesla),float,float): " % (str(specimen), str(treat_type))))))
        return GET_DC_PARAMS, FIRST_GET_DC, yn, DC_FIELD*1e-6, DC_PHI, DC_THETA

    specnum = - int(specnum)
    input_dir_path, output_dir_path = pmag.fix_directories(input_dir_path, dir_path)
    DC_FIELD = float(labfield) * 1e-6
    # the format does not record the direction of the lab field: when it is not given, it is
    # written as nan and inferred from the data
    infer_direction = phi in (None, "") or theta in (None, "")
    DC_PHI = np.nan if infer_direction else float(phi)
    DC_THETA = np.nan if infer_direction else float(theta)
    #try:
    #    DC_FIELD = float(labfield) * 1e-6
    #    DC_PHI = float(phi)
    #    DC_THETA = float(theta)
#    except ValueError:
#        raise ValueError(
#            'problem with your dc parameters. please provide a labfield in microTesla and a phi and theta in degrees.')
#    yn = ''
#    if DC_FIELD == 0 and DC_PHI == 0 and DC_THETA == 0:
#        print('-I- Required values for labfield, phi, and theta not provided!  Will try to get these interactively')
#        GET_DC_PARAMS = True
#    else:
#        GET_DC_PARAMS = False

# With the above commented out( GET_DC_PARAMS does not get set and this function fails below so setting it here. NAJ
    GET_DC_PARAMS = False
    if locname == '' or locname == None:
        locname = 'unknown'
    samp_con, Z, message = pmag.parse_samp_con(samp_con)
    if message:
        print(message)
        return False, message

    # get file names and open magfile to start reading data
    magfile = pmag.resolve_file_name(magfile, input_dir_path)
    input_dir_path = os.path.split(magfile)[0]
    FIRST_GET_DC = True
    try:
        file_input = open(magfile, 'r')
    except IOError as ex:
        print(ex)
        print(("bad sam file name: ", magfile))
        return False, "bad sam file name"
    File = file_input.readlines()
    file_input.close()
    if len(File) == 1:
        File = File[0].split('\r')
        File = [x+"\r\n" for x in File]

    # define initial variables
    SpecRecs, SampRecs, SiteRecs, LocRecs, MeasRecs = [], [], [], [], []
    skipped = []
    sids, ln, format, citations = [], 0, 'CIT', "This study"
    # the measurement record of each line of each specimen file (None for a line not converted),
    # and the sample and orientation of each specimen, for the fits of an .LSQ file
    line_records, specimen_info = {}, {}
    formats = ['CIT', '2G', 'APP', 'JRA']

    if File[ln].strip() == 'CIT':
        ln += 1
    LocRec = {}
    LocRec["location"] = locname
    LocRec["citations"] = citations
    LocRec['analysts'] = user
    comment = File[ln]
    if comment == 'CIT':
        format = comment
        ln += 1
    comment = File[ln]
    print(comment)
    ln += 1
    specimens, samples, sites = [], [], []
    if format == 'CIT':
        line = File[ln].split()
        site_lat = line[0]
        site_lon = line[1]
        if float(site_lon) < 0 or float(site_lon) >= 360:
            decimals = len(site_lon.split('.')[1]) if '.' in site_lon else 0
            site_lon = '%.*f' % (decimals, float(site_lon) % 360)
        LocRec["lat_n"] = site_lat
        LocRec["lon_e"] = site_lon
        LocRec["lat_s"] = site_lat
        LocRec["lon_w"] = site_lon
        LocRecs.append(LocRec)
        Cdec = float(line[2])
        for k in range(ln+1, len(File)):
            line = File[k]
            rec = line.split()
            if rec == []:
                continue
            specimen = rec[0]
            specimens.append(specimen)
    missing = [specimen for specimen in specimens
               if not os.path.isfile(os.path.join(input_dir_path, specimen))]
    if missing:
        message = '{} lists {} specimen file(s) that are not in {}: {}'.format(
            os.path.basename(magfile), len(missing), input_dir_path, ', '.join(missing))
        if len(missing) == len(specimens):
            print('-E- ' + message)
            return False, message
        print('-W- ' + message + '; they are left out')
        specimens = [specimen for specimen in specimens if specimen not in missing]
    if norm == 'g':  # as cit_magic.py -n documents it
        norm = 'gm'
    for specimen in specimens:
        SpecRec, SampRec, SiteRec = {}, {}, {}
        if sampname == "":
            if specnum != 0:
               sample = specimen[:specnum]
            else:
               sample = specimen
        else:
            sample=sampname
        if sitename:
            site = sitename
        else:
            site = pmag.parse_site(sample, samp_con, Z)
        SpecRec['specimen'] = specimen
        SpecRec['sample'] = sample
        SpecRec['citations'] = citations
        SpecRec['analysts'] = user
        SampRec['sample'] = sample
        SampRec['site'] = site
        SampRec['citations'] = citations
        SampRec['method_codes'] = methods
        SampRec['azimuth_dec_correction'] = '%7.1f' % (Cdec)
        SampRec['analysts'] = user
        SiteRec['site'] = site
        SiteRec['location'] = locname
        SiteRec['citations'] = citations
        SiteRec['lat'] = site_lat
        SiteRec['lon'] = site_lon
        SiteRec['analysts'] = user
        f = open(os.path.join(input_dir_path, specimen), 'r')
        Lines = f.readlines()
        f.close()
        comment = Lines[0].strip()
        info = Lines[1].split()
        volmass = float(info[-1])
        if volmass == 1.0:
            print('Warning: %s volume/mass is 1.0, taken as not normalized (LP-NOMAG); '
                  'set it to 1.001 if it really is 1.0.' % specimen)
            SpecRec['weight'] = ""
            SpecRec['volume'] = ""
            SpecRec['method_codes'] = 'LP-NOMAG'
        elif norm == "gm":
            SpecRec['volume'] = ''
            SpecRec['weight'] = '%10.3e' % (volmass*1e-3)  # grams to kg
        elif norm == "kg":
            SpecRec['volume'] = ''
            SpecRec['weight'] = '%10.3e' % volmass
        elif norm == "cc":
            SpecRec['weight'] = ""
            SpecRec['volume'] = '%10.3e' % (volmass*1e-6)
        elif norm == "m3":
            SpecRec['weight'] = ""
            SpecRec['volume'] = '%10.3e' % (volmass)
        else:
            print('Warning: Unknown normalization unit ',
                  norm, '. Using default of cc')
            SpecRec['weight'] = ""
            SpecRec['volume'] = '%10.3e' % (volmass*1e-6)
        # the CIT sample line holds strikes: the core strike is 90 degrees clockwise of the
        # core azimuth, and the bedding strike 90 degrees counterclockwise of the dip direction;
        # both are wrapped into [0, 360) so a strike under 90 does not give a negative azimuth
        dip = float(info[-2])
        dip_direction = (float(info[-3])+Cdec+90.) % 360.
        sample_dip = -float(info[-4])
        sample_azimuth = (float(info[-5])+Cdec-90.) % 360.
        if len(info) > 5:
            SampRec['height'] = info[-6]
        else:
            SampRec['height'] = '0'
        specimen_info[specimen] = (sample, sample_azimuth, sample_dip)
        records = line_records.setdefault(specimen, [])
        SampRec['azimuth'] = '%7.1f' % (sample_azimuth)
        SampRec['dip'] = '%7.1f' % (sample_dip)
        SampRec['bed_dip'] = '%7.1f' % (dip)
        SampRec['bed_dip_direction'] = '%7.1f' % (dip_direction)
        SampRec['geologic_classes'] = ''
        SampRec['geologic_types'] = ''
        SampRec['lithologies'] = ''
        # the declination correction applies to every sample (e.g. a sun compass reading),
        # so SO-CMD-NORTH is always set; any user method codes (e.g. SO-SUN) are kept too
        sample_codes = ['SO-CMD-NORTH']
        user_codes = methods.split(':') if isinstance(methods, str) else list(methods)
        sample_codes += [code for code in user_codes if code and code not in sample_codes]
        # the CIT programs write the orientation method on the specimen file's first line
        # (e.g. "sun compass orientation"); a sun compass reading replaces SO-MAG
        if 'sun compass' in comment.lower() and 'SO-SUN' not in sample_codes:
            sample_codes = [code for code in sample_codes if code != 'SO-MAG'] + ['SO-SUN']
        SampRec['method_codes'] = ':'.join(sample_codes)
        for line_number, line in enumerate(Lines[2:len(Lines)]):
            if line == '\n':
                continue
            MeasRec = SpecRec.copy()
            MeasRec.pop('sample')
            MeasRec.pop('method_codes', None)
            MeasRec['analysts'] = user
            MeasRec['description'] = ''
#           Remove volume and weight as they do not exits in the magic_measurement table
            del MeasRec["volume"]
            del MeasRec["weight"]
            # USGS files have blank for an AF demag value when measurement is the NRM. njarboe
            if line[0:6] == 'AF    ':
                line = 'NRM' + line[3:]
            treat_type = line[0:3]
            if treat_type[1] == '.':
                treat_type = 'NRM'
            treat = line[2:6]
            try:
                float(treat)
            except ValueError:
                treat = line[3:6]
                if treat.strip() == '':
                    if treat_type.startswith('TT'):
                        # with its line, so that two such steps in a row are not averaged
                        print('Warning: %s: a TT step without a temperature is written as a measurement without '
                              'a treatment (LT-NO).' % specimen)
                        MeasRec['description'] = 'TT step without a temperature in line {} of the CIT file'.format(
                            line_number + 3)
                else:
                    try:
                        float(treat)
                    except ValueError:
                        treat = line.split()[1]
            if treat_type.startswith('NRM'):
                MeasRec['method_codes'] = 'LT-NO'
                MeasRec['meas_temp'] = '273'
                MeasRec['treat_temp'] = '273'
                MeasRec['treat_dc_field'] = '0'
                MeasRec['treat_dc_field_phi'] = '%1.2f' % DC_PHI
                MeasRec['treat_dc_field_theta'] = '%1.2f' % DC_THETA
                MeasRec['treat_ac_field'] = '0'
            elif treat_type.startswith('LT') or treat_type.upper().startswith('LN2'):
                MeasRec['method_codes'] = 'LT-LT-Z'
                MeasRec['meas_temp'] = '273'
                MeasRec['treat_temp'] = '77'
                MeasRec['treat_dc_field'] = '0'
                MeasRec['treat_dc_field_phi'] = '%1.2f' % DC_PHI
                MeasRec['treat_dc_field_theta'] = '%1.2f' % DC_THETA
                MeasRec['treat_ac_field'] = '0'
            elif treat_type.startswith('AF') or treat_type.startswith('MAF'):
                MeasRec['method_codes'] = 'LT-AF-Z'
                if treat_type.startswith('AFz'):
                    MeasRec['method_codes'] = 'LT-AF-Z-Z'
                MeasRec['meas_temp'] = '273'
                MeasRec['treat_temp'] = '273'
                MeasRec['treat_dc_field'] = '0'
                MeasRec['treat_dc_field_phi'] = '%1.2f' % DC_PHI
                MeasRec['treat_dc_field_theta'] = '%1.2f' % DC_THETA
                if treat.strip() == '':
                    MeasRec['treat_ac_field'] = '0'
                else:
                    scale = 1e-4 if oersted else 1e-3
                    try:
                        MeasRec['treat_ac_field'] = '%10.3e' % (
                            float(treat) * scale)
                    except ValueError as e:
                        print(os.path.join(input_dir_path, specimen))
                        raise e
            elif treat_type.startswith('ARM'):
                MeasRec['method_codes'] = "LP-ARM"
                MeasRec['meas_temp'] = '273'
                MeasRec['treat_temp'] = '273'
                MeasRec['treat_dc_field'] = '0'
                MeasRec['treat_dc_field_phi'] = '%1.2f' % DC_PHI
                MeasRec['treat_dc_field_theta'] = '%1.2f' % DC_THETA
                if treat.strip() == '':
                    MeasRec['treat_ac_field'] = '0'
                else:
                    MeasRec['method_codes'] = "LP-ARM-AFD"
                    MeasRec['treat_ac_field'] = '%10.3e' % (float(treat)*1e-3)
            # ARM with bias field defined in first 6 charachters for Scott Bogue
            elif treat_type.startswith('B'):      # "B" code for Scott Bogue.
                # The first two digits after B is the AF demag level in mT and the next 3 are the bias field in uT.
                # Need to straighten out the treatment value.
                AC_DEMAG_FIELD = float(treat_type[1:2])*1e-3  # treat_type contains the AF treatment value in this case
                DC_FIELD=float(treat)*1e-6 # treat is what is normally the last 3 digits of the demag code
                if treat_type[1:2] == '00':
                    MeasRec['method_codes'] = "LP-ARM:LT-NO:LP-DIR-AF"
                else:
                    MeasRec['method_codes'] = "LP-ARM-AFD:LT-AF-Z:LP-DIR-AF"
                MeasRec['meas_temp'] = '273'
                MeasRec['treat_temp'] = '273'
                MeasRec['treat_dc_field'] = '0'
                MeasRec['treat_dc_field_phi'] = '%1.2f' % DC_PHI
                MeasRec['treat_dc_field_theta'] = '%1.2f' % DC_THETA
                MeasRec['treat_ac_field'] = '%10.3e' % (AC_DEMAG_FIELD)
                MeasRec['treat_dc_field'] = '%1.2e' % DC_FIELD
            # ARM with bias field defined in first 6 charachters for Scott Bogue
            elif treat_type.startswith('D'): # "D" code for Scott Bogue
                # The first two digits after D is the bias field in uT and the next three are the demag level in orestead (divided by to get mT).
                DC_FIELD=float(treat_type[1:2])*1e-6 # treat is what is normally the last 3 digits of the demag code. In this case used for bias field in uT.
                AC_DEMAG_FIELD = float(treat)*1e-4  # Convert to Tesla. treat_type contains the AF treatment value in oe 
                if treat == '000':
                    MeasRec['method_codes'] = "LP-ARM:LT-NO:LP-DIR-AF"
                else:
                    MeasRec['method_codes'] = "LP-ARM-AFD:LT-AF-Z:LP-DIR-AF"
                MeasRec['meas_temp'] = '273'
                MeasRec['treat_temp'] = '273'
                MeasRec['treat_dc_field'] = '0'
                MeasRec['treat_dc_field_phi'] = '%1.2f' % DC_PHI
                MeasRec['treat_dc_field_theta'] = '%1.2f' % DC_THETA
                MeasRec['treat_ac_field'] = '%10.3e' % (AC_DEMAG_FIELD)
                MeasRec['treat_dc_field'] = '%1.2e' % DC_FIELD
            elif treat_type.startswith('IRM'):
                if GET_DC_PARAMS:
                    GET_DC_PARAMS, FIRST_GET_DC, yn, DC_FIELD, DC_PHI, DC_THETA = get_dc_params(
                        FIRST_GET_DC, specimen, treat_type, yn)
                MeasRec['method_codes'] = "LT-IRM"
                MeasRec['meas_temp'] = '273'
                MeasRec['treat_temp'] = '273'
                MeasRec['treat_dc_field'] = '%1.2e' % DC_FIELD
                MeasRec['treat_dc_field_phi'] = '%1.2f' % DC_PHI
                MeasRec['treat_dc_field_theta'] = '%1.2f' % DC_THETA
                MeasRec['treat_ac_field'] = '0'
            elif treat_type.startswith('TT'):
                MeasRec['method_codes'] = 'LT-T-Z'
                MeasRec['meas_temp'] = '273'
                if treat.strip() == '':
                    MeasRec['treat_temp'] = '273'
                else:
                    MeasRec['treat_temp'] = '%7.1f' % (float(treat)+273)
                MeasRec['treat_dc_field'] = '0'
                MeasRec['treat_dc_field_phi'] = '%1.2f' % DC_PHI
                MeasRec['treat_dc_field_theta'] = '%1.2f' % DC_THETA
                MeasRec['treat_ac_field'] = '0'
                #for MIT paleointensity format
                if treat_type[2] == 'I':
                    MeasRec['method_codes'] = 'LT-T-I'
                    MeasRec['treat_dc_field'] = '%1.2e' % DC_FIELD
                elif treat_type[2] == 'P':
                    MeasRec['method_codes'] = 'LT-PTRM-I'
                    MeasRec['treat_dc_field'] = '%1.2e' % DC_FIELD

            elif line[4] == '0':  # assume decimal IZZI format 0 field thus can hardcode the dc fields
                MeasRec['method_codes'] = 'LT-T-Z'
                MeasRec['meas_temp'] = '273'
                try:
                    MeasRec['treat_temp'] = str(int(treat_type) + 273)
                except ValueError as e:
                    print(specimen)
                    raise e
                MeasRec['treat_dc_field'] = '0'
                MeasRec['treat_dc_field_phi'] = '%1.2f' % DC_PHI
                MeasRec['treat_dc_field_theta'] = '%1.2f' % DC_THETA
                MeasRec['treat_ac_field'] = '0'
            elif line[4] == '1':  # assume decimal IZZI format in constant field
                if GET_DC_PARAMS:
                    GET_DC_PARAMS, FIRST_GET_DC, yn, DC_FIELD, DC_PHI, DC_THETA = get_dc_params(
                        FIRST_GET_DC, specimen, treat_type, yn)
                MeasRec['method_codes'] = 'LT-T-I'
                MeasRec['meas_temp'] = '273'
                MeasRec['treat_temp'] = str(int(treat_type) + 273)
                MeasRec['treat_dc_field'] = '%1.2e' % DC_FIELD
                MeasRec['treat_dc_field_phi'] = '%1.2f' % DC_PHI
                MeasRec['treat_dc_field_theta'] = '%1.2f' % DC_THETA
                MeasRec['treat_ac_field'] = '0'
            elif line[4] == '2':  # assume decimal IZZI format PTRM step
                if GET_DC_PARAMS:
                    GET_DC_PARAMS, FIRST_GET_DC, yn, DC_FIELD, DC_PHI, DC_THETA = get_dc_params(
                        FIRST_GET_DC, specimen, treat_type, yn)
                MeasRec['method_codes'] = 'LT-PTRM-I'
                MeasRec['meas_temp'] = '273'
                MeasRec['treat_temp'] = str(int(treat_type) + 273)
                MeasRec['treat_dc_field'] = '%1.2e' % DC_FIELD
                MeasRec['treat_dc_field_phi'] = '%1.2f' % DC_PHI
                MeasRec['treat_dc_field_theta'] = '%1.2f' % DC_THETA
                MeasRec['treat_ac_field'] = '0'
            elif line[4] == '3':  # assume decimal IZZI format PTRM tail check
                if GET_DC_PARAMS:
                    GET_DC_PARAMS, FIRST_GET_DC, yn, DC_FIELD, DC_PHI, DC_THETA = get_dc_params(
                        FIRST_GET_DC, specimen, treat_type, yn)
                MeasRec['method_codes'] = 'LT-PTRM-Z'
                MeasRec['meas_temp'] = '273'
                MeasRec['treat_temp'] = str(int(treat_type) + 273)
                MeasRec['treat_dc_field'] = '0'
                MeasRec['treat_dc_field_phi'] = '%1.2f' % DC_PHI
                MeasRec['treat_dc_field_theta'] = '%1.2f' % DC_THETA
                MeasRec['treat_ac_field'] = '0'
            else:
                print("Warning: %s: treatment '%s' not understood, line skipped." % (specimen, line[0:6].strip()))
                skipped.append(specimen)
                records.append(None)
                continue
#           Some MIT files have and extra digit in the exponent of the magnetude.
#           That makes those files not compliant with the cit measurement file spec.
#           Not sure if we should just print an error message and exit. For now we accept the file and fix it.
#           The first digit of the exponent, which should always be zero, is cut out of the line if column 39 is not ' '
#           (before the core-frame direction is read, since the extra digit shifts it by one column)
            if line[39] != ' ':
                line = line[0:37] + line[38:]
            MeasRec['dir_dec'] = line[46:51]
            MeasRec['dir_inc'] = line[52:58]
            M = '%8.2e' % (float(line[31:39])*volmass*1e-3)  # convert to Am2
            MeasRec['magn_moment'] = M
            MeasRec['dir_csd'] = '%7.1f' % (eval(line[41:46]))
            MeasRec["meas_n_orient"] = meas_n_orient
            MeasRec['standard'] = 'u'
            if instrument:
                MeasRec['instrument_codes'] = instrument
            if len(line) > 60:
                # the end of the line is the instrument name (truncated) and the measurement
                # date and time; neither is an instrument code
                stamp = line[85:].split()
                if len(stamp) >= 3:
                    MeasRec['timestamp'] = '{}T{}'.format(stamp[-2], stamp[-1])
                MeasRec['magn_x_sigma'] = '%8.2e' % (
                    float(line[58:67])*1e-8)  # (convert e-5emu to Am2)
                MeasRec['magn_y_sigma'] = '%8.2e' % (float(line[67:76])*1e-8)
                MeasRec['magn_z_sigma'] = '%8.2e' % (float(line[76:85])*1e-8)
            MeasRecs.append(MeasRec)
            records.append(MeasRec)
        SpecRecs.append(SpecRec)
        if sample not in samples:
            samples.append(sample)
            SampRecs.append(SampRec)
        if site not in sites:
            sites.append(site)
            SiteRecs.append(SiteRec)

    if not MeasRecs and skipped:
        message = 'no measurements read: the treatments of the lines are not understood'
        print(message)
        return False, message
    if not MeasRecs:
        print('-I- the specimen files hold no measurements; only the orientations are written')
    lost = sorted(set(skipped) - {rec['specimen'] for rec in MeasRecs})
    if lost:
        print('Warning: no line of {} specimen(s) was read: {}'.format(len(lost), ', '.join(lost)))
    if lsq_file:
        lsq_path = pmag.resolve_file_name(lsq_file, input_dir_path)
        if not os.path.isfile(lsq_path):
            message = 'no .LSQ file {}'.format(lsq_path)
            print('-E- ' + message)
            return False, message
        fit_rows, messages = _cit_lsq_rows(lsq_path, line_records, specimen_info, user)
        for message in messages:
            print('-W- ' + message)
        print('-I- {} fits read from {}'.format(len(fit_rows) // 3, os.path.basename(lsq_path)))
        SpecRecs.extend(fit_rows)
    con = cb.Contribution(output_dir_path, read_tables=[])

    if infer_direction:
        _fill_lab_field_direction(MeasRecs, os.path.basename(magfile), fallback='', fmt='%1.2f')
    MeasOuts = pmag.measurements_methods3(MeasRecs, noave)
    _fill_required_codes(SpecRecs, SampRecs, MeasOuts)
    con.add_magic_table_from_data(dtype='specimens', data=SpecRecs)
    con.add_magic_table_from_data(dtype='samples', data=SampRecs)
    con.add_magic_table_from_data(dtype='sites', data=SiteRecs)
    con.add_magic_table_from_data(dtype='locations', data=LocRecs)
    con.add_magic_table_from_data(dtype='measurements', data=MeasOuts)

    con.tables['specimens'].write_magic_file(
        custom_name=spec_file, dir_path=output_dir_path)
    con.tables['samples'].write_magic_file(
        custom_name=samp_file, dir_path=output_dir_path)
    con.tables['sites'].write_magic_file(
        custom_name=site_file, dir_path=output_dir_path)
    con.tables['locations'].write_magic_file(
        custom_name=loc_file, dir_path=output_dir_path)
    con.tables['measurements'].write_magic_file(
        custom_name=meas_file, dir_path=output_dir_path)

    return True, meas_file


# generic_magic conversion

def generic(magfile="", dir_path=".", meas_file="measurements.txt",
            spec_file="specimens.txt", samp_file="samples.txt", site_file="sites.txt",
            loc_file="locations.txt", user="", labfield=0, labfield_phi=None, labfield_theta=None,
            experiment="", cooling_times_list=[], sample_nc=[1, 0], site_nc=[1, 0],
            location="unknown", lat="", lon="", noave=False, input_dir_path=""):

    """
    Convert generic file to MagIC file(s)

    Parameters
    ----------
    mag_file : str
        input file name
    dir_path : str
        output directory, default "."
    meas_file : str
        output measurement file name, default "measurements.txt"
    spec_file : str
        output specimen file name, default "specimens.txt"
    samp_file: str
        output sample file name, default "samples.txt"
    site_file : str
        output site file name, default "sites.txt"
    loc_file : str
        output location file name, default "locations.txt"
    user : str
        user name, default ""
    labfield : float
        dc lab field (in micro tesla); written to the measurements in tesla
    labfield_phi : float
        declination 0-360 of the lab field in specimen coordinates (-1 with
        labfield_theta -1: a direction that changes, left blank). The file
        does not record it: when not given it is inferred from the data (the
        mean direction of the pTRMs gained at the in-field steps, the
        nearest coordinate axis when within 15 degrees of it), with a
        warning, and a PI or CR file whose pTRMs cannot be found is not
        converted
    labfield_theta : float
        inclination -90 - 90
    experiment : str
        experiment type, see info below
    cooling_times_list : list or str
        cooling rates in [K/minutes], as a list or a string separated by commas,
        ordered at the same order as XXX.10,XXX.20 ...XX.70
    sample_nc : list
        sample naming convention, default [1, 0], see info below
    site_nc : list
        site naming convention, default [1, 0], see info below
    location : str
        location name, default "unknown"
    lat : float
        latitude, default ""
    lon : float
        longitude, default ""
    noave : bool
       do not average duplicate measurements, default False (so by default, DO average)
    input_dir_path : str
        input file directory IF different from dir_path, default ""


    Info
    --------
    Experiment type:
        Demag:
            AF and/or Thermal
        PI:
            paleointenisty thermal experiment (ZI/IZ/IZZI)
        ATRM n:

            ATRM in n positions (n=6)

        AARM n:
            AARM in n positions
        CR:
            cooling rate experiment
            The treatment coding of the measurement file should be: XXX.00,XXX.10, XXX.20 ...XX.70 etc. (XXX.00 is optional)
            where XXX in the temperature and .10,.20... are running numbers of the cooling rates steps.
            XXX.00 is optional zerofield baseline. XXX.70 is alteration check.
            if using this type, you must also provide cooling rates in [K/minutes] in cooling_times_list
            separated by comma, ordered at the same order as XXX.10,XXX.20 ...XX.70

            No need to specify the cooling rate for the zerofield
            But users need to make sure that there are no duplicate meaurements in the file

        NLT:
            non-linear-TRM experiment (not supported yet)

    Sample orientation:
        Where the file gives directions in specimen (dec_s, inc_s) and geographic
        (dec_g, inc_g) coordinates, the sample azimuth and dip are fitted to every
        step of every specimen of the sample (pmag.get_azpl_from_pairs), and the
        bedding likewise from the geographic and tilt-corrected (dec_t, inc_t)
        directions (pmag.get_tilt_from_pairs). They are left blank, with a warning,
        where the directions fit two orientations (e.g. a single direction) or none.

    Specimen-sample naming convention:
        X determines which kind of convention (initial characters, terminal characters, or delimiter
        Y determines how many characters to remove to go from specimen --> sample OR which delimiter to use
        X=0 Y=n: specimen is distinguished from sample by n initial characters.
                 (example: generic(sample_nc=[0, 4], ...)
                  if n=4 then and specimen = mgf13a then sample = mgf13)
        X=1 Y=n: specimen is distiguished from sample by n terminate characters.
                 (example: generic(sample_nc=[1, 1], ...))
                  if n=1 then and specimen = mgf13a then sample = mgf13)
        X=2 Y=c: specimen is distinguishing from sample by a delimiter.
                 (example: generic(sample_nc=[2, "-"]))
                  if c=- then and specimen = mgf13-a then sample = mgf13)
        default: sample is the same as specimen name

    Sample-site naming convention:
        X determines which kind of convention (initial characters, terminal characters, or delimiter
        Y determines how many characters to remove to go from sample --> site OR which delimiter to use
        X=0 Y=n: sample is distiguished from site by n initial characters.
                 (example: generic(site_nc=[0, 3]))
                  if n=3 then and sample = mgf13 then sample = mgf)
        X=1 Y=n: sample is distiguished from site by n terminate characters.
                 (example: generic(site_nc=[1, 2]))
                  if n=2 and sample = mgf13 then site = mgf)
        X=2 Y=c: specimen is distiguishing from sample by a delimiter.
                 (example: generic(site_nc=[2, "-"]))
                  if c='-' and sample = 'mgf-13' then site = mgf)
        default: site name is the same as sample name


    """

    # --------------------------------------
    # functions
    # --------------------------------------

    def sort_magic_file(path, ignore_lines_n, sort_by_this_name):
        '''
        reads a file with headers. Each line is stored as a dictionary following the headers.
        Lines are sorted in DATA by the sort_by_this_name header
        DATA[sort_by_this_name]=[dictionary1,dictionary2,...]
        '''
        DATA = {}
        fin = open(path, 'r')
        # ignore first lines
        for i in range(ignore_lines_n):
            fin.readline()
        # header
        line = fin.readline()
        header = line.strip('\n').split('\t')
        # print header
        for line in fin.readlines():
            if line[0] == "#":
                continue
            tmp_data = {}
            tmp_line = line.strip('\n').split('\t')
            # print tmp_line
            for i in range(len(tmp_line)):
                if i >= len(header):
                    continue
                tmp_data[header[i]] = tmp_line[i]
            DATA[tmp_data[sort_by_this_name]] = tmp_data
        fin.close()
        return(DATA)

    def read_generic_file(path, average_replicates):
        '''
        reads a generic file format. If average_replicates==True average replicate measurements.
        Rrturns a Data dictionary with measurements line sorted by specimen
        Data[specimen_name][dict1,dict2,...]
        '''
        Data = {}
        Fin = open(path, 'r')
        header = Fin.readline().strip('\n').split('\t')
        duplicates = []
        for line in Fin.readlines():
            tmp_data = {}
            # found_duplicate=False
            l = line.strip('\n').split('\t')
            for i in range(min(len(header), len(l))):
                tmp_data[header[i]] = l[i]
            specimen = tmp_data['specimen']
            if specimen not in list(Data.keys()):
                Data[specimen] = []
            Data[specimen].append(tmp_data)
        Fin.close()
        # search from duplicates
        for specimen in list(Data.keys()):
            x = len(Data[specimen])-1
            new_data = []
            duplicates = []
            for i in range(1, x):
                while i < len(Data[specimen]) and Data[specimen][i]['treatment'] == Data[specimen][i-1]['treatment'] and Data[specimen][i]['treatment_type'] == Data[specimen][i-1]['treatment_type']:
                    duplicates.append(Data[specimen][i])
                    del(Data[specimen][i])
                if len(duplicates) > 0:
                    if average_replicates:
                        duplicates.append(Data[specimen][i-1])
                        Data[specimen][i-1] = average_duplicates(duplicates)
                        print("-W- WARNING: averaging %i duplicates for specimen %s treatmant %s" %
                              (len(duplicates), specimen, duplicates[-1]['treatment']))
                        duplicates = []
                    else:
                        Data[specimen][i-1] = duplicates[-1]
                        print("-W- WARNING: found %i duplicates for specimen %s treatmant %s. Taking the last measurement only" %
                              (len(duplicates), specimen, duplicates[-1]['treatment']))
                        duplicates = []

                if i == len(Data[specimen])-1:
                    break

        return(Data)

    def average_duplicates(duplicates):
        '''
        average replicate measurements.
        '''
        carts_s, carts_g, carts_t = [], [], []
        for rec in duplicates:
            moment = float(rec['moment'])
            if 'dec_s' in list(rec.keys()) and 'inc_s' in list(rec.keys()):
                if rec['dec_s'] != "" and rec['inc_s'] != "":
                    dec_s = float(rec['dec_s'])
                    inc_s = float(rec['inc_s'])
                    cart_s = pmag.dir2cart([dec_s, inc_s, moment])
                    carts_s.append(cart_s)
            if 'dec_g' in list(rec.keys()) and 'inc_g' in list(rec.keys()):
                if rec['dec_g'] != "" and rec['inc_g'] != "":
                    dec_g = float(rec['dec_g'])
                    inc_g = float(rec['inc_g'])
                    cart_g = pmag.dir2cart([dec_g, inc_g, moment])
                    carts_g.append(cart_g)
            if 'dec_t' in list(rec.keys()) and 'inc_t' in list(rec.keys()):
                if rec['dec_t'] != "" and rec['inc_t'] != "":
                    dec_t = float(rec['dec_t'])
                    inc_t = float(rec['inc_t'])
                    cart_t = pmag.dir2cart([dec_t, inc_t, moment])
                    carts_t.append(cart_t)
        if len(carts_s) > 0:
            carts = np.array(carts_s)
            x_mean = np.mean(carts[:, 0])
            y_mean = np.mean(carts[:, 1])
            z_mean = np.mean(carts[:, 2])
            mean_dir = pmag.cart2dir([x_mean, y_mean, z_mean])
            mean_dec_s = "%.2f" % mean_dir[0]
            mean_inc_s = "%.2f" % mean_dir[1]
            mean_moment = "%10.3e" % mean_dir[2]
        else:
            mean_dec_s, mean_inc_s = "", ""
        if len(carts_g) > 0:
            carts = np.array(carts_g)
            x_mean = np.mean(carts[:, 0])
            y_mean = np.mean(carts[:, 1])
            z_mean = np.mean(carts[:, 2])
            mean_dir = pmag.cart2dir([x_mean, y_mean, z_mean])
            mean_dec_g = "%.2f" % mean_dir[0]
            mean_inc_g = "%.2f" % mean_dir[1]
            mean_moment = "%10.3e" % mean_dir[2]
        else:
            mean_dec_g, mean_inc_g = "", ""

        if len(carts_t) > 0:
            carts = np.array(carts_t)
            x_mean = np.mean(carts[:, 0])
            y_mean = np.mean(carts[:, 1])
            z_mean = np.mean(carts[:, 2])
            mean_dir = pmag.cart2dir([x_mean, y_mean, z_mean])
            mean_dec_t = "%.2f" % mean_dir[0]
            mean_inc_t = "%.2f" % mean_dir[1]
            mean_moment = "%10.3e" % mean_dir[2]
        else:
            mean_dec_t, mean_inc_t = "", ""

        meanrec = {}
        for key in list(duplicates[0].keys()):
            if key in ['dec_s', 'inc_s', 'dec_g', 'inc_g', 'dec_t', 'inc_t', 'moment']:
                continue
            else:
                meanrec[key] = duplicates[0][key]
        meanrec['dec_s'] = mean_dec_s
        meanrec['dec_g'] = mean_dec_g
        meanrec['dec_t'] = mean_dec_t
        meanrec['inc_s'] = mean_inc_s
        meanrec['inc_g'] = mean_inc_g
        meanrec['inc_t'] = mean_inc_t
        meanrec['moment'] = mean_moment
        return meanrec

    def get_upper_level_name(name, nc):
        '''
        get sample/site name from specimen/sample using naming convention
        '''
        if float(nc[0]) == 0:
            if float(nc[1]) != 0:
                number_of_char = int(nc[1])
                high_name = name[:number_of_char]
            else:
                high_name = name
        elif float(nc[0]) == 1:
            if float(nc[1]) != 0:
                number_of_char = int(nc[1])*-1
                high_name = name[:number_of_char]
            else:
                high_name = name
        elif float(nc[0]) == 2:
            d = str(nc[1])
            name_splitted = name.split(d)
            if len(name_splitted) == 1:
                high_name = name_splitted[0]
            else:
                high_name = d.join(name_splitted[:-1])
        else:
            high_name = name
        return high_name

    def merge_pmag_recs(old_recs):
        recs = {}
        recs = copy.deepcopy(old_recs)
        headers = []
        for rec in recs:
            for key in list(rec.keys()):
                if key not in headers:
                    headers.append(key)
        for rec in recs:
            for header in headers:
                if header not in list(rec.keys()):
                    rec[header] = ""
        return recs

    # --------------------------------------
    # start conversion from generic
    # --------------------------------------

    # format and validate variables

    input_dir_path, dir_path = pmag.fix_directories(input_dir_path, dir_path)
    labfield = float(labfield) * 1e-6  # microtesla to tesla
    # the file does not record the direction of the lab field: when it is not given, it is
    # written as nan and inferred from the data
    infer_direction = labfield_phi in (None, "") or labfield_theta in (None, "")
    if infer_direction:
        labfield_phi, labfield_theta = np.nan, np.nan
    labfield_phi = float(labfield_phi)
    labfield_theta = float(labfield_theta)

    if magfile:
        magfile = pmag.resolve_file_name(magfile, input_dir_path)
        try:
            input = open(magfile, 'r')
        except:
            print("bad mag file:", magfile)
            return False, "bad mag file"
    else:
        print("mag_file field is required option")
        return False, "mag_file field is required option"

    if not experiment:
        print("-E- Must provide experiment. Please provide experiment type of: Demag, PI, ATRM n (n of positions), CR (see below for format), NLT")
        return False, "Must provide experiment. Please provide experiment type of: Demag, PI, ATRM n (n of positions), CR (see help for format), NLT"

    if 'ATRM' in experiment:
        try:
            experiment, atrm_n_pos = experiment.split()
            atrm_n_pos = int(atrm_n_pos)
        except:
            experiment = 'ATRM'
            atrm_n_pos = 6
    if 'AARM' in experiment:
        try:
            experiment, aarm_n_pos = experiment.split()
            aarm_n_pos = int(aarm_n_pos)
        except:
            experiment = 'AARM'
            aarm_n_pos = 6

    if experiment == 'CR':
        # a list, or a string of rates separated by commas (as on the command line)
        if isinstance(cooling_times_list, str):
            cooling_times_list = cooling_times_list.split(',')
        cooling_times_list = [str(c).strip() for c in cooling_times_list if str(c).strip()]
        if not cooling_times_list:
            message = "cooling_times_list (the cooling rates in K/min) is required for a CR experiment"
            print("-E- " + message)
            return False, message
        noave = True

    if 'NLT' in experiment:
        message = "NLT experiments are not supported yet"
        print("-E- " + message)
        return False, message

    # PHI, THETA = -1, -1 stands for a field direction that changes (anisotropy);
    # it is not a direction, so it is left blank where the field is fixed
    lab_field_direction_given = not (labfield_phi == -1 and labfield_theta == -1)
    if experiment in ['PI', 'CR'] and not lab_field_direction_given:
        print("-W- WARNING: lab field direction given as -1 -1; treat_dc_field_phi and "
              "treat_dc_field_theta are left blank")

    # --------------------------------------
    # read data from generic file
    # --------------------------------------

    mag_data = read_generic_file(magfile, not noave)

    # --------------------------------------
    # sample orientation and bedding, from every step of every specimen
    # of the sample that gives directions in two coordinate systems
    # --------------------------------------

    def has_direction(line, coordinates):
        return line.get("dec_" + coordinates, "") != "" and line.get("inc_" + coordinates, "") != ""

    geo_pairs, tilt_pairs = {}, {}
    for specimen in mag_data:
        sample = get_upper_level_name(specimen, sample_nc)
        for line in mag_data[specimen]:
            if has_direction(line, "s") and has_direction(line, "g"):
                geo_pairs.setdefault(sample, []).append(
                    [float(line[key]) for key in ["dec_s", "inc_s", "dec_g", "inc_g"]])
            if has_direction(line, "g") and has_direction(line, "t"):
                tilt_pairs.setdefault(sample, []).append(
                    [float(line[key]) for key in ["dec_g", "inc_g", "dec_t", "inc_t"]])
    # largest misfit (degrees) of a recovered orientation that is accepted:
    # directions given to whole degrees are fitted within 1.5 degrees
    max_orientation_misfit = 2.
    sample_orientations = {}
    for sample, pairs in geo_pairs.items():
        az, pl, misfit, alternative = pmag.get_azpl_from_pairs(pairs)
        if misfit > max_orientation_misfit:
            print("-W- WARNING: no single azimuth and dip of sample %s reproduces its "
                  "geographic directions (misfit up to %.1f degrees); its orientation is "
                  "left blank" % (sample, misfit))
        elif alternative is not None:
            print("-W- WARNING: the directions of sample %s fit two orientations, azimuth/dip "
                  "%.1f/%.1f and %.1f/%.1f (e.g. a single direction, or parallel directions); "
                  "its orientation is left blank" % (sample, az, pl, alternative[0], alternative[1]))
        else:
            sample_orientations[sample] = ("%.1f" % az, "%.1f" % pl)
    sample_beddings = {}
    for sample, pairs in tilt_pairs.items():
        bed_dip_direction, bed_dip, misfit = pmag.get_tilt_from_pairs(pairs)
        if misfit > max_orientation_misfit:
            print("-W- WARNING: no single bedding orientation of sample %s reproduces its "
                  "tilt-corrected directions (misfit up to %.1f degrees); its bedding is "
                  "left blank" % (sample, misfit))
        else:
            sample_beddings[sample] = ("%.1f" % bed_dip_direction, "%.1f" % bed_dip)

    # --------------------------------------
    # for each specimen get the data, and translate it to MagIC format
    # --------------------------------------

    MeasRecs, SpecRecs, SampRecs, SiteRecs, LocRecs = [], [], [], [], []
    specimens_list = sorted(mag_data.keys())
    for specimen in specimens_list:
        measurement_running_number = 0
        this_specimen_treatments = []  # a list of all treatments
        MeasRecs_this_specimen = []
        LP_this_specimen = []  # a list of all lab protocols
        IZ, ZI = 0, 0  # counter for IZ and ZI steps

        for meas_line in mag_data[specimen]:

            # ------------------
            # trivial MeasRec data
            # ------------------

            MeasRec, SpecRec, SampRec, SiteRec, LocRec = {}, {}, {}, {}, {}

            specimen = meas_line['specimen']
            sample = get_upper_level_name(specimen, sample_nc)
            site = get_upper_level_name(sample, site_nc)
            sample_method_codes = ""
            azimuth, dip, DipDir, Dip = "", "", "", ""

            MeasRec['citations'] = "This study"
            MeasRec["specimen"] = specimen
            MeasRec['analysts'] = user
            MeasRec["instrument_codes"] = ""
            MeasRec["quality"] = 'g'
            MeasRec["treat_step_num"] = "%i" % measurement_running_number
            MeasRec["magn_moment"] = '%10.3e' % (
                float(meas_line["moment"])*1e-3)  # in Am^2
            MeasRec["meas_temp"] = '273.'  # room temp in kelvin

            # ------------------
            #  decode treatments from treatment column in the generic file
            # ------------------

            treatment = []
            treatment_code = str(meas_line['treatment']).split(".")
            treatment.append(float(treatment_code[0]))
            if len(treatment_code) == 1:
                treatment.append(0)
            else:
                treatment.append(float(treatment_code[1]))
            if experiment == 'Demag':
                # X is the temperature or peak field itself (Y is always 0)
                treatment[0] = float(meas_line['treatment'])
            elif treatment[1] >= 10 and treatment[1] % 10 == 0:
                # step codes written with two digits: XXX.10, XXX.20 ... XXX.70
                treatment[1] = treatment[1] / 10

            # ------------------
            #  lab field direction
            # ------------------

            if experiment in ['PI', 'NLT', 'CR']:
                # zerofield step, tail check or additivity check (in a CR experiment, Y=3 and
                # Y=4 are the third and fourth rates)
                if treatment[1] == 0 or (experiment == 'PI' and treatment[1] in (3, 4)):
                    MeasRec["treat_dc_field"] = "0"
                    MeasRec["treat_dc_field_phi"] = "0"
                    MeasRec["treat_dc_field_theta"] = "0"
                elif not labfield:
                    print(
                        "-W- WARNING: labfield (-dc) is a required argument for this experiment type")
                    return False, "labfield (-dc) is a required argument for this experiment type"
                else:
                    MeasRec["treat_dc_field"] = '%8.3e' % (float(labfield))
                    if lab_field_direction_given:
                        MeasRec["treat_dc_field_phi"] = "%.2f" % (
                            float(labfield_phi))
                        MeasRec["treat_dc_field_theta"] = "%.2f" % (
                            float(labfield_theta))
                    else:
                        MeasRec["treat_dc_field_phi"] = ""
                        MeasRec["treat_dc_field_theta"] = ""
            else:
                MeasRec["treat_dc_field"] = ""
                MeasRec["treat_dc_field_phi"] = ""
                MeasRec["treat_dc_field_theta"] = ""

            # ------------------
            # treatment temperature/peak field
            # ------------------

            if experiment == 'Demag':
                if meas_line['treatment_type'] == 'A':
                    MeasRec['treat_temp'] = "273."
                    MeasRec["treat_ac_field"] = "%.3e" % (treatment[0]*1e-3)
                elif meas_line['treatment_type'] == 'N':
                    MeasRec['treat_temp'] = "273."
                    MeasRec["treat_ac_field"] = ""
                else:
                    MeasRec['treat_temp'] = "%.2f" % (treatment[0]+273.)
                    MeasRec["treat_ac_field"] = ""
            else:
                MeasRec['treat_temp'] = "%.2f" % (treatment[0]+273.)
                MeasRec["treat_ac_field"] = ""

            # ---------------------
            # Lab treatment
            # Lab protocol
            # ---------------------

            # ---------------------
            # Lab treatment and lab protocoal for NRM:
            # ---------------------

            if float(meas_line['treatment']) == 0:
                LT = "LT-NO"
                LP = ""  # will be filled later after finishing reading all measurements line

            # ---------------------
            # Lab treatment and lab protocoal for paleointensity experiment
            # ---------------------

            elif experiment == 'PI':
                LP = "LP-PI-TRM"
                if treatment[1] == 0:
                    LT = "LT-T-Z"
                elif treatment[1] == 1 or treatment[1] == 10:  # infield
                    LT = "LT-T-I"
                elif treatment[1] == 2 or treatment[1] == 20:  # pTRM check
                    LT = "LT-PTRM-I"
                    LP = LP+":"+"LP-PI-ALT-PTRM"
                elif treatment[1] == 3 or treatment[1] == 30:  # Tail check
                    LT = "LT-PTRM-MD"
                    LP = LP+":"+"LP-PI-BT-MD"
                elif treatment[1] == 4 or treatment[1] == 40:  # Additivity check
                    LT = "LT-PTRM-AC"
                    LP = LP+":"+"LP-PI-BT-MD"
                else:
                    print("-E- unknown measurement code specimen %s treatmemt %s" %
                          (meas_line['specimen'], meas_line['treatment']))
                    MeasRec = {}
                    continue
                # save all treatment in a list
                # we will use this later to distinguidh between ZI / IZ / and IZZI

                this_specimen_treatments.append(float(meas_line['treatment']))
                if LT == "LT-T-Z":
                    if float(treatment[0]+0.1) in this_specimen_treatments:
                        LP = LP+":"+"LP-PI-IZ"
                if LT == "LT-T-I":
                    if float(treatment[0]+0.0) in this_specimen_treatments:
                        LP = LP+":"+"LP-PI-ZI"
            # ---------------------
            # Lab treatment and lab protocoal for demag experiment
            # ---------------------

            elif "Demag" in experiment:
                if meas_line['treatment_type'] == 'A':
                    LT = "LT-AF-Z"
                    LP = "LP-DIR-AF"
                else:
                    LT = "LT-T-Z"
                    LP = "LP-DIR-T"

            # ---------------------
            # Lab treatment and lab protocoal for ATRM experiment
            # ---------------------

            elif experiment in ['ATRM', 'AARM']:

                if experiment == 'ATRM':
                    LP = "LP-AN-TRM"
                    n_pos = atrm_n_pos
                    if n_pos != 6:
                        print(
                            "the program does not support ATRM in %i position." % n_pos)
                        continue

                if experiment == 'AARM':
                    LP = "LP-AN-ARM"
                    n_pos = aarm_n_pos
                    if n_pos != 6:
                        print(
                            "the program does not support AARM in %i position." % n_pos)
                        continue

                if treatment[1] == 0:
                    if experiment == 'ATRM':
                        LT = "LT-T-Z"
                        MeasRec['treat_temp'] = "%.2f" % (treatment[0]+273.)
                        MeasRec["treat_ac_field"] = ""

                    else:
                        LT = "LT-AF-Z"
                        MeasRec['treat_temp'] = "273."
                        MeasRec["treat_ac_field"] = "%.3e" % (
                            treatment[0]*1e-3)
                    MeasRec["treat_dc_field"] = '0'
                    MeasRec["treat_dc_field_phi"] = '0'
                    MeasRec["treat_dc_field_theta"] = '0'
                else:
                    if experiment == 'ATRM':
                        # alteration check as final measurement
                        if float(treatment[1]) == 70 or float(treatment[1]) == 7:
                            LT = "LT-PTRM-I"
                        else:
                            LT = "LT-T-I"
                    else:
                        LT = "LT-AF-I"
                        # an ARM: the peak AC field of the step (mT in the file), at room temperature
                        MeasRec['treat_temp'] = "273."
                        MeasRec["treat_ac_field"] = "%.3e" % (
                            treatment[0]*1e-3)
                    if not labfield:
                        print(
                            "-W- WARNING: labfield (-dc) is a required argument for this experiment type")
                        return False, "labfield (-dc) is a required argument for this experiment type"
                    MeasRec["treat_dc_field"] = '%8.3e' % (float(labfield))

                    # find the direction of the lab field in two ways:

                    # (1) using the treatment coding (XX.1=+x, XX.2=+y, XX.3=+z, XX.4=-x, XX.5=-y, XX.6=-z)
                    tdec = [0, 90, 0, 180, 270, 0, 0, 90, 0]
                    tinc = [0, 0, 90, 0, 0, -90, 0, 0, 90]
                    if treatment[1] < 10:
                        ipos_code = int(treatment[1]) - 1
                    else:
                        ipos_code = int(treatment[1] / 10) - 1

                    # (2) using the magnetization
                    if meas_line["dec_s"] != "":
                        DEC = float(meas_line["dec_s"])
                        INC = float(meas_line["inc_s"])
                    elif meas_line["dec_g"] != "":
                        DEC = float(meas_line["dec_g"])
                        INC = float(meas_line["inc_g"])
                    elif meas_line["dec_t"] != "":
                        DEC = float(meas_line["dec_t"])
                        INC = float(meas_line["inc_t"])
                    if DEC < 0 and DEC > -359:
                        DEC = 360.+DEC

                    if INC < 45 and INC > -45:
                        if DEC > 315 or DEC < 45:
                            ipos_guess = 0
                        if DEC > 45 and DEC < 135:
                            ipos_guess = 1
                        if DEC > 135 and DEC < 225:
                            ipos_guess = 3
                        if DEC > 225 and DEC < 315:
                            ipos_guess = 4
                    else:
                        if INC > 45:
                            ipos_guess = 2
                        if INC < -45:
                            ipos_guess = 5
                    # prefer the guess over the code
                    ipos = ipos_guess
                    # check it
                    if treatment[1] != 7 and treatment[1] != 70:
                        if ipos_guess != ipos_code:
                            print("-W- WARNING: check specimen %s step %s, anistropy measurements, coding does not match the direction of the lab field" % (
                                specimen, meas_line['treatment']))
                    MeasRec["treat_dc_field_phi"] = '%7.1f' % (tdec[ipos])
                    MeasRec["treat_dc_field_theta"] = '%7.1f' % (tinc[ipos])

            # ---------------------
            # Lab treatment and lab protocoal for cooling rate experiment
            # ---------------------

            elif experiment == "CR":

                LP = "LP-CR-TRM"
                MeasRec["treat_temp"] = '%8.3e' % (
                    float(treatment[0])+273.)  # temp in kelvin

                if treatment[1] == 0:
                    LT = "LT-T-Z"
                    MeasRec["treat_dc_field"] = "0"
                    MeasRec["treat_dc_field_phi"] = '0'
                    MeasRec["treat_dc_field_theta"] = '0'
                else:
                    if treatment[1] == 7:  # alteration check as final measurement
                        LT = "LT-PTRM-I"
                    else:
                        LT = "LT-T-I"
                    # the lab field and its direction are set above

                    indx = int(treatment[1])-1
                    # alteration check matjed as 0.7 in the measurement file
                    if indx == 6:
                        cooling_time = cooling_times_list[-1]
                    elif indx < len(cooling_times_list):
                        cooling_time = cooling_times_list[indx]
                    else:
                        message = ("specimen %s step %s has no cooling rate in cooling_times_list (%s)" %
                                   (specimen, meas_line['treatment'], ",".join(cooling_times_list)))
                        print("-E- " + message)
                        return False, message
                    MeasRec["description"] = "cooling_rate" + \
                        ":"+cooling_time+":"+"K/min"

            # ---------------------
            # method_codes for this measurement only
            # LP will be fixed after all measurement lines are read
            # ---------------------

            MeasRec["method_codes"] = LT+":"+LP

            # --------------------
            # deal with specimen orientation and different coordinate system
            # --------------------

            found_s, found_geo, found_tilt = False, False, False
            if "dec_s" in list(meas_line.keys()) and "inc_s" in list(meas_line.keys()):
                if meas_line["dec_s"] != "" and meas_line["inc_s"] != "":
                    found_s = True
                MeasRec["dir_dec"] = meas_line["dec_s"]
                MeasRec["dir_inc"] = meas_line["inc_s"]
            if "dec_g" in list(meas_line.keys()) and "inc_g" in list(meas_line.keys()):
                if meas_line["dec_g"] != "" and meas_line["inc_g"] != "":
                    found_geo = True
            if "dec_t" in list(meas_line.keys()) and "inc_t" in list(meas_line.keys()):
                if meas_line["dec_t"] != "" and meas_line["inc_t"] != "":
                    found_tilt = True

            # -----------------------------
            # specimen coordinates: no
            # geographic coordinates: yes
            # -----------------------------

            if found_geo and not found_s:
                MeasRec["dir_dec"] = meas_line["dec_g"]
                MeasRec["dir_inc"] = meas_line["inc_g"]
                azimuth = "0"
                dip = "0"

            # -----------------------------
            # specimen coordinates: no
            # geographic coordinates: no
            # -----------------------------
            if not found_geo and not found_s:
                print("-E- ERROR: sample %s does not have dec_s/inc_s or dec_g/inc_g. Ignore specimen %s " %
                      (sample, specimen))
                break

            # -----------------------------
            # specimen coordinates: yes
            # geographic coordinates: yes
            #
            # the orientation is fitted above to every step of the sample
            # (one pair of directions has two solutions)
            # -----------------------------
            if found_geo and found_s and sample in sample_orientations:
                azimuth, dip = sample_orientations[sample]

            # -----------------------------
            # specimen coordinates: yes
            # geographic coordinates: no
            # -----------------------------
            if not found_geo and found_s and "Demag" in experiment:
                print("-W- WARNING: missing dip or azimuth for sample %s" % sample)

            # -----------------------------
            # tilt-corrected coordinates: yes
            # geographic coordinates: no
            # -----------------------------
            if found_tilt and not found_geo:
                print(
                    "-E- ERROR: missing geographic data for sample %s. Ignoring tilt-corrected data " % sample)

            # -----------------------------
            # tilt-corrected coordinates: yes
            # geographic coordinates: yes
            # -----------------------------
            # (fitted above to every step of the sample)
            if found_tilt and found_geo and sample in sample_beddings:
                DipDir, Dip = sample_beddings[sample]

            # -----------------------------
            # samples method codes: an orientation recovered from the
            # specimen and geographic directions, or else unknown
            # -----------------------------
            if found_geo and found_s and sample in sample_orientations:
                sample_method_codes = "SO-REC"
            elif found_tilt or found_geo:
                sample_method_codes = "SO-NO"

            if specimen != "" and specimen not in [x['specimen'] if 'specimen' in list(x.keys()) else "" for x in SpecRecs]:
                SpecRec['specimen'] = specimen
                SpecRec['sample'] = sample
                SpecRec['citations'] = "This study"
                SpecRecs.append(SpecRec)
            if sample != "" and sample not in [x['sample'] if 'sample' in list(x.keys()) else "" for x in SampRecs]:
                SampRec['sample'] = sample
                SampRec['site'] = site
                SampRec['citations'] = "This study"
                SampRec['azimuth'] = azimuth
                SampRec['dip'] = dip
                SampRec['bed_dip_direction'] = DipDir
                SampRec['bed_dip'] = Dip
                SampRec['method_codes'] = sample_method_codes
                SampRecs.append(SampRec)
            if site != "" and site not in [x['site'] if 'site' in list(x.keys()) else "" for x in SiteRecs]:
                SiteRec['site'] = site
                SiteRec['location'] = location
                SiteRec['citations'] = "This study"
                SiteRec['lat'] = lat
                SiteRec['lon'] = lon
                SiteRecs.append(SiteRec)
            if location != "" and location not in [x['location'] if 'location' in list(x.keys()) else "" for x in LocRecs]:
                LocRec['location'] = location
                LocRec['citations'] = "This study"
                LocRec['lat_n'] = lat
                LocRec['lon_e'] = lon
                LocRec['lat_s'] = lat
                LocRec['lon_w'] = lon
                LocRecs.append(LocRec)

            MeasRecs_this_specimen.append(MeasRec)
            measurement_running_number += 1
            # -------

        # -------
        # after reading all the measurements lines for this specimen
        # 1) add experiments
        # 2) fix method_codes with the correct lab protocol
        # -------
        LP_this_specimen = []
        for MeasRec in MeasRecs_this_specimen:
            method_codes = MeasRec["method_codes"].split(":")
            for code in method_codes:
                if "LP" in code and code not in LP_this_specimen:
                    LP_this_specimen.append(code)
        # check IZ/ZI/IZZI
        if "LP-PI-ZI" in LP_this_specimen and "LP-PI-IZ" in LP_this_specimen:
            LP_this_specimen.remove("LP-PI-ZI")
            LP_this_specimen.remove("LP-PI-IZ")
            LP_this_specimen.append("LP-PI-BT-IZZI")

        # add the right LP codes and fix experiment name
        for MeasRec in MeasRecs_this_specimen:
            # MeasRec["experiment"]=MeasRec["specimen"]+":"+":".join(LP_this_specimen)
            method_codes = MeasRec["method_codes"].split(":")
            LT = ""
            for code in method_codes:
                if code[:3] == "LT-":
                    LT = code
                    break
            MeasRec["method_codes"] = LT+":"+":".join(LP_this_specimen)
            MeasRec["method_codes"] = MeasRec["method_codes"].strip(":")
            MeasRecs.append(MeasRec)

    # --
    # write tables to file
    # --

    if infer_direction:
        found, message = _fill_lab_field_direction(MeasRecs, os.path.basename(magfile), fallback=None, fmt='%.2f')
        if not found:
            return False, message
    MeasOuts = pmag.measurements_methods3(MeasRecs, noave)
    _fill_required_codes(SpecRecs, SampRecs, MeasOuts)
    con = cb.Contribution(dir_path, read_tables=[])

    con.add_magic_table_from_data(dtype='specimens', data=SpecRecs)
    con.add_magic_table_from_data(dtype='samples', data=SampRecs)
    con.add_magic_table_from_data(dtype='sites', data=SiteRecs)
    con.add_magic_table_from_data(dtype='locations', data=LocRecs)
    con.add_magic_table_from_data(dtype='measurements', data=MeasOuts)

    con.tables['specimens'].write_magic_file(custom_name=spec_file,dir_path=dir_path)
    con.tables['samples'].write_magic_file(custom_name=samp_file,dir_path=dir_path)
    con.tables['sites'].write_magic_file(custom_name=site_file,dir_path=dir_path)
    con.tables['locations'].write_magic_file(custom_name=loc_file,dir_path=dir_path)
    con.tables['measurements'].write_magic_file(custom_name=meas_file,dir_path=dir_path)

    return True, meas_file


### COL_magic conversion (Paleomagnetism.org)

# Lab formats whose Paleomagnetism.org importers set a fixed volume (cm^3) because the file
# gives magnetizations (A/m) without one: a moment from it would rest on that volume
_COL_ASSUMED_VOLUMES = {'ANU': 10, 'JR5': 10, 'JR6': 10, 'CENIEH': 10, 'CENIEHREG': 10,
                        'MUNICH': 10, 'XIAN': 10, 'RS3': 1}
_COL_PROTOCOLS = {'thermal': 'LP-DIR-T', 'alternating': 'LP-DIR-AF'}
_COL_STEP_UNITS = {'thermal': 'K', 'alternating': 'T'}


def _col_demag_type(value):
    """'thermal' or 'alternating' for a type given in a file or by the user (e.g. 'T', 'AF'), else None"""
    value = str(value).strip().lower()
    if value in ('thermal', 'th', 't'):
        return 'thermal'
    if value in ('alternating', 'af', 'a'):
        return 'alternating'
    return None


def _col_label_type(label):
    """the demagnetization type given by a step label (20mT, AF 40; 350C, T350, TT 350), or None"""
    label = str(label).strip()
    if re.search(r'mT$', label, re.I) or re.match(r'AF', label, re.I):
        return 'alternating'
    if re.search(r'\d\s*(°|º)?C$', label, re.I) or re.match(r'(TT|TH|T)\s*\d', label, re.I):
        return 'thermal'
    return None


def _col_type_from_labels(steps):
    """the demagnetization type of the first step whose label gives one, or None"""
    return next((kind for kind in (_col_label_type(step['step']) for step in steps) if kind), None)


def _col_step_value(label):
    """the first number in a step label, in degrees C or mT; 0 for the NRM (NRM, an empty
    label, or a type without a number such as AF); None for other labels without a number.
    A minus sign counts only at the start of the label (-196, and not TT-350)"""
    label = str(label).strip()
    number = re.search(r'\d*\.?\d+', label)
    if number is None:
        return 0. if re.match(r'^(NRM|N|AF|A|TH|T|)$', label, re.I) else None
    negative = re.match(r'[-\u2212]\s*$', label[:number.start()])
    return -float(number.group(0)) if negative else float(number.group(0))


def _col_treatments(spec, demag_type, use_labels=True):
    """the type, value (degrees C or mT), treat_temp, treat_ac_field and step code of each step.
    The type of a step is the one its label gives, else the type of the specimen. A type given in
    the file applies to every step, unless the labels show both types: some laboratories write
    alternating fields as T 50. The NRM has the type of the step after it. CIT files (format
    CALTECH) give alternating fields in gauss."""
    label_types = {_col_label_type(step['step']) for step in spec['steps']} - {None}
    use_labels = use_labels and (not _col_demag_type(spec.get('demagnetizationType')) or len(label_types) == 2)
    treatments = []
    for k, step in enumerate(spec['steps']):
        kind = (_col_label_type(step['step']) if use_labels else None) or demag_type
        value = _col_step_value(step['step'])
        if kind == 'alternating':
            value = abs(value) / (10. if spec.get('format') == 'CALTECH' else 1.)
        if value == 0 or (kind == 'thermal' and k == 0 and 0 < value <= 25):
            treatments.append((kind, 0., 273., 0., 'LT-NO'))
        elif kind == 'thermal':
            treatments.append((kind, value, value + 273., 0., 'LT-LT-Z' if value < 0 else 'LT-T-Z'))
        else:
            treatments.append((kind, value, 273., round(value * 1e-3, 12), 'LT-AF-Z'))
    for k in range(len(treatments) - 2, -1, -1):
        if treatments[k][4] == 'LT-NO' and not (use_labels and _col_label_type(spec['steps'][k]['step'])):
            treatments[k] = (treatments[k + 1][0],) + treatments[k][1:]
    return treatments


def _col_round(value, reference):
    """value rounded to the number of decimals of reference (e.g. azimuth % 360), without float noise"""
    decimals = str(reference).split('.')[1] if '.' in str(reference) else ''
    return round(value, len(decimals))


def _col_is_set(value):
    return value is not None and value != ""


def _col_direction(vector):
    """declination, inclination and length of a Paleomagnetism.org vector
    {'x': north, 'y': east, 'z': down}"""
    return pmag.cart2dir([vector['x'], vector['y'], vector['z']])


def _col_fit_steps(steps, fit):
    """the steps (indices) a fit uses, and whether they are ambiguous. A fit keeps the labels of
    its steps and only visible steps can be selected, so each label is matched in order to the
    next visible step with that label (or, without one, the next step with it). The steps are
    ambiguous when another visible step has one of the labels."""
    indices, start = [], 0
    for label in fit['steps']:
        found = None
        for visible_only in (True, False):
            for k in range(start, len(steps)):
                if steps[k]['step'] == label and (not visible_only or steps[k].get('visible') is not False):
                    found = k
                    break
            if found is not None:
                break
        if found is None:
            continue
        indices.append(found)
        start = found + 1
    ambiguous = any(k not in indices and step.get('visible') is not False and step['step'] in fit['steps']
                    for k, step in enumerate(steps))
    return indices, ambiguous


def _col_excluded_steps(steps, fits, treatments):
    """the steps (indices) written with quality b, so that the fits can be re-made from the
    measurements: hidden steps, and steps that a fit does not use although they are between its
    first and last step, or have a treatment within its range (a repeated step measured after
    the fit, for example). A step that a fit uses is not excluded; if another fit leaves it out
    (or the steps of a fit are ambiguous), the specimen is returned as a conflict. The treatments
    (treatments, from _col_treatments) are compared within a demagnetization type; the NRM is 0
    in either type."""
    skipped, used, conflict = set(), set(), False
    for fit in fits:
        indices, ambiguous = _col_fit_steps(steps, fit)
        conflict = conflict or ambiguous
        if not indices:
            continue
        used.update(indices)
        skipped.update(k for k in range(min(indices), max(indices) + 1) if k not in indices)
        for kind in _COL_PROTOCOLS:
            in_fit = [treatments[k] for k in indices if treatments[k][0] == kind or treatments[k][4] == 'LT-NO']
            if in_fit and (any(treat[4] != 'LT-NO' for treat in in_fit) or len(in_fit) == len(indices)):
                low, high = min(treat[1] for treat in in_fit), max(treat[1] for treat in in_fit)
                # the NRM is in the range of a fit that starts at 0, not of one that starts at -196
                skipped.update(k for k, treat in enumerate(treatments) if k not in indices and
                               (low == 0 if treat[4] == 'LT-NO' else treat[0] == kind) and low <= treat[1] <= high)
    hidden = {k for k, step in enumerate(steps) if step.get('visible') is False}
    return (skipped | hidden) - used, conflict or bool(skipped & used)


def _col_mean_position(positions):
    """the mean (on the sphere) of [latitude, longitude] positions, as (lat, lon) with lon in 0-360"""
    positions = [p for p in positions if _col_is_set(p[0]) and _col_is_set(p[1])]
    if not positions:
        return None
    lat, lon = np.radians(np.array(positions, dtype=float)).T
    x, y, z = np.sum(np.cos(lat) * np.cos(lon)), np.sum(np.cos(lat) * np.sin(lon)), np.sum(np.sin(lat))
    return (round(float(np.degrees(np.arctan2(z, np.hypot(x, y)))), 6),
            round(float(np.degrees(np.arctan2(y, x)) % 360.), 6))


def _col_join(values):
    """the distinct, non-empty values joined with ':'"""
    out = []
    for value in values:
        if _col_is_set(value) and str(value).strip() and str(value) not in out:
            out.append(str(value))
    return ':'.join(out)


def _col_ages(ages):
    """the age columns of a site from the (age, ageMin, ageMax) of its specimens in Ma: their age
    (the mean when they differ) and the lowest and highest bounds"""
    def numbers(k):
        return [float(age[k]) for age in ages if _col_is_set(age[k])]
    age, low, high = numbers(0), numbers(1), numbers(2)
    rec = {}
    if age:
        rec['age'] = age[0] if len(set(age)) == 1 else sum(age) / len(age)
    if low:
        rec['age_low'] = min(low)
    if high:
        rec['age_high'] = max(high)
    if rec:
        rec['age_unit'] = 'Ma'
    return rec


def _col_volume(spec):
    """the specimen volume in cm^3, or None when the file gives none or it was assumed on import"""
    try:
        volume = float(spec.get('volume'))
    except (TypeError, ValueError):
        return None
    if not volume > 0 or spec.get('volumeAssumed') or _COL_ASSUMED_VOLUMES.get(spec.get('format')) == volume:
        return None
    return volume


def _col_utrecht_intensity_bug(spec):
    """True for specimens imported from the Utrecht format by Paleomagnetism.org 2.0.0-2.0.1,
    which stored the moments (pAm^2) instead of the magnetizations (microA/m)"""
    try:
        version = [int(re.match(r'\d+', part).group(0)) for part in str(spec.get('version')).split('.')[:3]]
    except (AttributeError, ValueError):
        return False
    return spec.get('format') == 'UTRECHT' and len(version) == 3 and version[:2] == [2, 0] and version[2] <= 1


def _col_magnetization(spec, length):
    """magn_moment (Am^2) and magn_volume (A/m) of a step whose vector has the given length"""
    volume = _col_volume(spec)
    moment_scale, volume_scale = None, None
    if spec.get('volumeAssumed'):
        # moments read with an assumed volume: the moment follows from that volume, and without
        # a readable one neither the moment nor the magnetization is known
        try:
            assumed = float(spec.get('volume'))
        except (TypeError, ValueError):
            assumed = 0.
        if assumed > 0:
            moment_scale = 1e-12 * assumed
    elif _col_utrecht_intensity_bug(spec):
        moment_scale = 1e-12
        if volume:
            volume_scale = 1e-6 / volume
    else:
        volume_scale = 1e-6
        if volume:
            moment_scale = 1e-12 * volume
    return (None if moment_scale is None else moment_scale * length,
            None if volume_scale is None else volume_scale * length)


def _col_location_type(specimens):
    """Outcrop for specimens at one position, Stratigraphic Section for several positions and
    stratigraphic levels, and Region otherwise, as Paleomagnetism.org decides it"""
    positioned = [s for s in specimens if _col_is_set(s.get('latitude')) and _col_is_set(s.get('longitude'))]
    if len({s['latitude'] for s in positioned}) == 1 and len({s['longitude'] for s in positioned}) == 1:
        return 'Outcrop'
    if len({s.get('level') for s in specimens}) > 1:
        return 'Stratigraphic Section'
    return 'Region'


def _col_longitude_bounds(longitudes):
    """west and east bounds (0-360) of longitudes: on either side of the widest gap between them"""
    lons = sorted({lon % 360. for lon in longitudes})
    west, east, gap = lons[0], lons[-1], lons[0] + 360. - lons[-1]
    for k in range(1, len(lons)):
        if lons[k] - lons[k - 1] > gap:
            west, east, gap = lons[k], lons[k - 1], lons[k] - lons[k - 1]
    return round(west, 10), round(east, 10)  # without float noise (-63.0315 % 360)


def col(mag_file="", dir_path=".", input_dir_path="",
        meas_file="measurements.txt", spec_file="specimens.txt",
        samp_file="samples.txt", site_file="sites.txt", loc_file="locations.txt",
        samp_con="", location="unknown", location_type="", demag="", meth_code="", user="",
        lat="", lon="", age="", age_low="", age_high="",
        geologic_classes="Not Specified", geologic_types="Not Specified", lithologies="",
        citations="This study", interpretations=True, tolerance=0.5):
    """
    Convert Paleomagnetism.org collection files (.col) to MagIC format files.

    Paleomagnetism.org (Koymans et al., 2016, 2020) saves the specimens of a
    collection as a JSON file (.col) from its interpretation portal: for each
    specimen the demagnetization steps in specimen coordinates, the core and
    bedding orientation, the position, age, geology and lithology, and the
    line and plane fits made in the program, each stored in specimen,
    geographic and tectonic coordinates.

    Parameters
    ----------
    mag_file : str or list of str
        input file name, or a list of file names; default "" converts every
        .col file in input_dir_path. All files go into one set of tables.
    dir_path : str
        working directory, default "."
    input_dir_path : str
        input file directory IF different from dir_path, default ""
    meas_file : str
        output measurement file name, default "measurements.txt"
    spec_file : str
        output specimen file name, default "specimens.txt"
    samp_file: str
        output sample file name, default "samples.txt"
    site_file : str
        output site file name, default "sites.txt"
    loc_file : str
        output location file name, default "locations.txt"
    samp_con : str
        sample/site naming convention, default "": the site is the collection
        (the name of the file, without .col); otherwise see info below
    location : str
        name of the location that holds all sites, default "unknown"
    location_type : str
        MagIC location type, default "": Outcrop when all specimens are at one
        position, Stratigraphic Section when they are at several positions and
        stratigraphic levels, Region otherwise
    demag : str or dict
        demagnetization type, "T" (thermal) or "AF" (alternating field), of
        specimens whose file gives none and whose step labels do not show it
        (20mT, AF40; 350C, T350); or a dictionary of specimen name to "T" or
        "AF", which also overrides the type in the file; default "": the
        conversion stops if a specimen has no type
    meth_code : str
        colon-delimited sampling and orientation method codes added to the
        samples table, default "", e.g. FS-FD:SO-MAG
    user : str
        analyst, default ""
    lat : float or str
        latitude of the specimens whose file gives none, default ""
    lon : float or str
        longitude of the specimens whose file gives none, default ""
    age : float or str
        age in Ma of the specimens whose file gives no age, default ""
    age_low : float or str
        lower bound of that age in Ma, default ""
    age_high : float or str
        upper bound of that age in Ma, default ""
    geologic_classes : str
        geologic classes of the samples, sites and location whose specimens
        give none, default "Not Specified"
    geologic_types : str
        geologic types of the sites (Paleomagnetism.org has none), default
        "Not Specified"
    lithologies : str
        lithologies of the samples, sites and location whose specimens give
        none, default "": left empty, to be filled in before uploading
    citations : str
        citations of every row, default "This study"
    interpretations : bool
        write the fits stored in the files to the specimens table (and check
        them against the orientation), default True
    tolerance : float
        largest angle in degrees allowed between the geographic (or tectonic)
        directions of the stored fits and those calculated from the converted
        orientation (or bedding), default 0.5

    Returns
    ---------
    Tuple : (True or False indicating if conversion was successful, file name written)

    Info
    --------
    Demagnetization type:
        The type of a specimen is the one in its file, else the one its step
        labels show, else demag. A specimen whose labels show both types
        (20mT, AF 40; 350C, T350) has alternating field and thermal steps; a
        fit over both has no step range, and its description gives the steps. For a type from demag, a warning is printed
        for thermal specimens with no step above 200 and for alternating field
        specimens with steps above 300.

    Measurements:
        The treatment of a step is the first number in its label, in degrees C
        (thermal) or mT (alternating field); NRM is 0. Steps whose label gives
        no treatment (e.g. 'nrn', 'CHT') are left out, with a warning and a
        note in the description of the specimen. A step of 0, or a first
        thermal step at or below 25 degrees C, is the NRM (LT-NO); the other
        steps are LT-T-Z, LT-LT-Z (below 0, e.g. -196) or LT-AF-Z, and every
        step has LP-DIR-T or LP-DIR-AF. The alternating fields of specimens
        imported from CIT files (format CALTECH) are in gauss.
        Steps without heating have treat_temp 273 K. The vectors are in
        microA/m, in specimen coordinates (x north, y east, z down):
        magn_volume (A/m) is written for every step and magn_moment (Am^2)
        where the file gives the specimen volume (in cm^3). Volumes that the
        Paleomagnetism.org importers set because the lab file has none (10 cm^3
        for Black Mountain, JR5, JR6, Cenieh, Munich and Xi'an files, 1 cm^3
        for RS3) are not used, nor written to the specimens table. The volume
        is recognized by its value, so a specimen of that format that really
        has that volume also gets magn_volume only.
        Specimens marked volumeAssumed were read from moments with an assumed
        volume and get magn_moment only (neither, if the volume cannot be
        read); specimens imported from the Utrecht format by
        Paleomagnetism.org 2.0.0-2.0.1 hold moments (pAm^2).
        MagIC gives a fit by its first and last step, so steps that the fit
        leaves out although they are between them in the sequence or in
        treatment (a repeated step measured after the fit, for example), and
        hidden steps that no fit uses, get quality b. A step label stored with
        a fit is matched to the next visible step with that label. A warning
        names the specimens in which a step left out of one fit is used by
        another, or steps with the same label cannot be told apart: their fits
        cannot be re-made from the measurements.

    Warnings:
        Each warning lists the first five names. Every row concerned is also
        noted in its description: the fits that cannot be re-made or that have
        steps not among the measurements, the specimens with steps left out,
        and the samples with specimens of different orientations or in more
        than one site.

    Orientation:
        Paleomagnetism.org gives the azimuth of the core (coreAzimuth) and the
        angle of the core axis from the vertical (coreDip; 90 for a horizontal
        core), and the bedding as strike (right-hand rule) and dip. They are
        converted to the MagIC convention:
            azimuth = coreAzimuth (modulo 360)
            dip = coreDip - 90 (the plunge of the specimen X axis)
            bed_dip_direction = beddingStrike + 90 (modulo 360)
            bed_dip = beddingDip
        The fits are rotated with pmag.dogeo and pmag.dotilt and compared with
        the geographic and tectonic directions stored in the file; the
        conversion stops if they differ by more than tolerance. With
        interpretations=False the fits are not checked.

    Interpretations:
        Each stored fit is written to the specimens table in specimen,
        geographic and (with bedding) tilt-corrected coordinates, with the
        directions stored in the file:
            line (TAU1)              DE-BFL    (MAD in dir_mad_free, and dir_dang)
            line anchored            DE-BFL-A  (MAD in dir_mad_anc)
            plane (TAU3)             DE-BFP    (the direction is the pole of the plane)
        The description of a plane says whether it goes through the origin
        (anchored) or the center of mass of its steps; pmag.domean fits planes
        through the origin. dir_comp is the group of the fit (e.g. ChRM),
        numbered when a specimen has more than one fit of a group.
        dir_n_measurements is the number of steps in the fit that are among
        the measurements; a warning names the specimens with a fit step that
        is not. A plane that was
        fitted to a mean direction (McFadden and McElhinny, 1988) has a second,
        "fitted" line in the file; it is not written as a fit, and the
        description of the plane gives its direction.

    Samples, sites and location:
        There is one row per sample (the sample of the file, or the specimen
        name) and per site, with the mean position of their specimens, their
        geology and lithology, and the protocol codes; the sample has the
        orientation, bedding and stratigraphic level (height) of its first
        specimen, the site the ages. A warning names the samples whose
        specimens have different orientations, and the samples that belong to
        more than one site (the same name in two collections, for example):
        their specimens are written in the first site. All sites are in one location,
        with the bounds (longitudes 0-360, across 0 when that spans less),
        ages, geology and lithology of all specimens.

    Files:
        A specimen may be saved in several collections, or twice in one. If
        its measurements and orientation are the same, it is written once with
        the fits of all copies; other copies are further experiments of the
        specimen (named <specimen>_<protocol>_2 ...).

    Sample naming convention:
        [1] XXXXY: where XXXX is an arbitrary length site designation and Y
            is the single character sample designation.  e.g., TG001a is the
            first sample from site TG001.
        [2] XXXX-YY: YY sample from site XXXX (XXX, YY of arbitrary length)
        [3] XXXX.YY: YY sample from site XXXX (XXX, YY of arbitrary length)
        [4-Z] XXXX[YYY]:  YYY is sample designation with Z characters from site XXX
        [5] site name = sample name
        [7-Z] [XXX]YYY:  XXX is site designation with Z characters from samples  XXXYYY
        A convention that leaves nothing of a sample name gives the sample name.
    """
    input_dir_path, output_dir_path = pmag.fix_directories(input_dir_path, dir_path)
    version_num = pmag.get_version()
    samp_con = str(samp_con)
    Z = 1
    if samp_con.startswith("4") or samp_con.startswith("7"):
        if "-" not in samp_con:
            message = "naming convention option [{}] must be in form {}-Z where Z is an integer".format(
                samp_con[0], samp_con[0])
            print(message)
            return False, message
        samp_con, Z = samp_con.split("-")

    # input files
    if isinstance(mag_file, (list, tuple)):
        mag_files = [pmag.resolve_file_name(f, input_dir_path) for f in mag_file]
    elif mag_file:
        mag_files = [pmag.resolve_file_name(mag_file, input_dir_path)]
    elif os.path.isdir(input_dir_path):
        mag_files = sorted(os.path.join(input_dir_path, f) for f in os.listdir(input_dir_path)
                           if f.lower().endswith('.col'))
    else:
        mag_files = []
    if not mag_files:
        print('no .col files found in', input_dir_path)
        return False, 'no .col files found'

    # output files
    meas_file = pmag.resolve_file_name(meas_file, output_dir_path)
    spec_file = pmag.resolve_file_name(spec_file, output_dir_path)
    samp_file = pmag.resolve_file_name(samp_file, output_dir_path)
    site_file = pmag.resolve_file_name(site_file, output_dir_path)
    loc_file = pmag.resolve_file_name(loc_file, output_dir_path)

    def same_copy(a, b):
        return ([[step.get(k) for k in ('step', 'x', 'y', 'z', 'visible')] for step in a['steps']] ==
                [[step.get(k) for k in ('step', 'x', 'y', 'z', 'visible')] for step in b['steps']] and
                all(a.get(k) == b.get(k) for k in ('sample', 'coreAzimuth', 'coreDip', 'beddingStrike',
                                                   'beddingDip', 'volume')))

    # read the files: copies of a specimen (the same steps and orientation) are used once, with the
    # fits of all copies; other specimens of the same name are further experiments of it
    copies = []
    for col_file in mag_files:
        file_name = os.path.split(col_file)[1]
        try:
            with open(col_file, encoding='utf-8') as f:
                specimens = json.load(f)['specimens']
            if not isinstance(specimens, list):
                raise TypeError
        except (IOError, ValueError, KeyError, TypeError):
            message = '{} is not a Paleomagnetism.org collection (.col) file'.format(file_name)
            print(message)
            return False, message
        collection = os.path.splitext(file_name)[0]
        for spec in specimens:
            if not spec.get('steps'):
                print('-W- {} ({}) has no steps, skipped'.format(spec.get('name'), collection))
                continue
            fits = list(spec.get('interpretations') or [])
            for entry in copies:
                if entry['spec']['name'] == spec['name'] and same_copy(entry['spec'], spec):
                    for fit in fits:
                        if not any(fit['steps'] == old['steps'] and fit['type'] == old['type'] and
                                   fit['anchored'] == old['anchored'] and fit.get('group') == old.get('group') and
                                   fit.get('fitted') == old.get('fitted') for old in entry['fits']):
                            entry['fits'].append(fit)
                    if fits and not entry['has_fits']:
                        entry['collection'], entry['has_fits'] = collection, True  # the site holding the fits
                    break
            else:
                copies.append({'collection': collection, 'spec': spec, 'fits': fits, 'has_fits': bool(fits)})

    # a copy of a specimen with the same measurements as another copy but another orientation, bedding
    # or selection of steps, and without fits of its own, would only write the series a second time
    # (with an orientation its sample cannot hold); it is left out
    def series(spec):
        return [[step.get(k) for k in ('step', 'x', 'y', 'z')] for step in spec['steps']]

    left_out = []
    for entry in list(copies):
        if entry['fits']:
            continue
        if any(other is not entry and other['spec']['name'] == entry['spec']['name'] and
               series(other['spec']) == series(entry['spec']) and other in copies and
               (other['fits'] or copies.index(other) < copies.index(entry)) for other in copies):
            copies.remove(entry)
            spec = entry['spec']
            left_out.append('{} ({}: core azimuth {}, dip {}, bedding strike {}, dip {})'.format(
                spec['name'], entry['collection'], *[spec.get(key) for key in
                                                     ('coreAzimuth', 'coreDip', 'beddingStrike', 'beddingDip')]))
    if left_out:
        print('-W- {} copies of a specimen hold the same measurements as another copy, with another orientation '
              'or bedding and no fits, and are left out: {}{}'.format(
                  len(left_out), '; '.join(left_out[:5]), '; ...' if len(left_out) > 5 else ''))

    # the demagnetization type of each specimen, and the values given for what the files lack
    untyped, unlikely, unreadable = [], [], {}
    for entry in copies:
        spec, name = entry['spec'], entry['spec']['name']
        demag_type = _col_demag_type(spec.get('demagnetizationType')) or _col_type_from_labels(spec['steps'])
        given = demag.get(name) if isinstance(demag, dict) else (None if demag_type else demag)
        if given:
            demag_type = _col_demag_type(given)
            values = [_col_step_value(step['step']) for step in spec['steps']]
            values = [v for v in values if v is not None]
            if demag_type == 'alternating' and spec.get('format') == 'CALTECH':
                values = [v / 10. for v in values]
            if values and demag_type == 'thermal' and max(values) <= 200:
                unlikely.append('{} (thermal, steps to {:g})'.format(name, max(values)))
            elif values and demag_type == 'alternating' and max(values) > 300:
                unlikely.append('{} (alternating field, steps to {:g})'.format(name, max(values)))
        if demag_type is None:
            untyped.append(name)
        entry['type'], entry['given'] = demag_type, bool(given)
        filled = dict(spec)
        # steps whose label gives no treatment (e.g. 'nrn', 'CHT') are left out, with a note
        readable = [step for step in spec['steps'] if _col_step_value(step['step']) is not None]
        if len(readable) < len(spec['steps']):
            unreadable[name] = [str(step['step']) for step in spec['steps']
                                if _col_step_value(step['step']) is None]
            filled['steps'] = readable
        if not (_col_is_set(spec.get('latitude')) and _col_is_set(spec.get('longitude'))) and \
                _col_is_set(lat) and _col_is_set(lon):
            filled['latitude'], filled['longitude'] = float(lat), float(lon)
        if not any(_col_is_set(spec.get(k)) for k in ('age', 'ageMin', 'ageMax')):
            for key, value in (('age', age), ('ageMin', age_low), ('ageMax', age_high)):
                if _col_is_set(value):
                    filled[key] = float(value)
        entry['spec'] = filled
    if untyped:
        message = ('{} specimen(s) have no demagnetization type ({}{}); give it with demag="T" or '
                   'demag="AF", or a dictionary of specimen names').format(
                       len(untyped), ', '.join(untyped[:5]), ', ...' if len(untyped) > 5 else '')
        print(message)
        return False, message
    if unlikely:
        print('-W- check the type given with demag of {} specimen(s): {}{}'.format(
            len(unlikely), ', '.join(unlikely[:5]), ', ...' if len(unlikely) > 5 else ''))
    if unreadable:
        listed = ['{} ({})'.format(name, ', '.join(labels)) for name, labels in unreadable.items()]
        print('-W- in {} specimen(s) steps whose label gives no treatment are left out (each is noted in '
              'the description of the specimen): {}{}'.format(
                  len(listed), '; '.join(listed[:5]), '; ...' if len(listed) > 5 else ''))
        empty = [entry['spec']['name'] for entry in copies if not entry['spec']['steps']]
        if empty:
            print('-W- {} specimen(s) have no readable steps and are skipped: {}'.format(len(empty), ', '.join(empty)))
            copies = [entry for entry in copies if entry['spec']['steps']]

    def classes(values):
        return _col_join(values) or geologic_classes

    def orientation(spec):
        """MagIC azimuth, dip, bed_dip_direction and bed_dip of a specimen ("" when not given)"""
        azimuth, dip, bed_dip_direction, bed_dip = "", "", "", ""
        if _col_is_set(spec.get('coreAzimuth')):
            azimuth = _col_round(float(spec['coreAzimuth']) % 360., spec['coreAzimuth'])
        if _col_is_set(spec.get('coreDip')):
            dip = _col_round((float(spec['coreDip']) - 90. + 180.) % 360. - 180., spec['coreDip'])
        if _col_is_set(spec.get('beddingStrike')):
            bed_dip_direction = _col_round((float(spec['beddingStrike']) + 90.) % 360., spec['beddingStrike'])
        if _col_is_set(spec.get('beddingDip')):
            bed_dip = float(spec['beddingDip'])
        return azimuth, dip, bed_dip_direction, bed_dip

    SpecRecs, MeasRecs = [], []
    samples, sites, sample_orientations, conflicts, skip_conflicts = {}, {}, {}, [], []
    site_conflicts, unmatched = {}, []
    experiments = {}
    for entry in copies:
        spec, fits, demag_type = entry['spec'], entry['fits'], entry['type']
        name = spec['name']
        treatments = _col_treatments(spec, demag_type, use_labels=not entry['given'])
        protocol = _col_join(_COL_PROTOCOLS[treat[0]] for treat in treatments)
        entry['protocol'] = protocol
        sample = spec.get('sample') or name
        if samp_con == "":
            site = entry['collection']
        else:
            site = pmag.parse_site(sample, samp_con, Z) or sample

        # orientation and bedding; the directions of the fits in each frame, as stored (checked
        # against those rotated with the converted orientation and bedding) or else rotated.
        # Without interpretations the fits are neither written nor checked.
        azimuth, dip, bed_dip_direction, bed_dip = orientation(spec)
        oriented = azimuth != "" and dip != ""
        tilted = oriented and bed_dip_direction != "" and bed_dip != ""
        directions = []
        for fit in (fits if interpretations else []):
            plane = fit['type'] == 'TAU3'
            frames = {'specimen': _col_direction(fit['specimen']['coordinates'])[:2]}
            if oriented:
                frames['geographic'] = pmag.dogeo(frames['specimen'][0], frames['specimen'][1], azimuth, dip)
            if tilted:
                frames['tectonic'] = pmag.dotilt(frames['geographic'][0], frames['geographic'][1],
                                                 bed_dip_direction, bed_dip)
            for frame in ('geographic', 'tectonic'):
                stored = (fit.get(frame) or {}).get('coordinates')
                if frame not in frames or not stored:
                    if plane and frame in frames and frames[frame][1] > 0:
                        frames[frame] = ((frames[frame][0] + 180.) % 360., -frames[frame][1])  # upper hemisphere
                    continue
                misfit = pmag.angle(frames[frame], _col_direction(stored)[:2])[0]
                if plane:
                    misfit = min(misfit, 180. - misfit)
                if misfit > tolerance:
                    message = ('{} ({}): a fit rotated with the converted orientation differs from the {} '
                               'direction stored in the file by {:.1f} degrees').format(
                                   name, entry['collection'], frame, misfit)
                    print(message)
                    return False, message
                frames[frame] = _col_direction(stored)[:2]
            directions.append(frames)

        # samples and sites
        if sample not in samples:
            samples[sample] = {'site': site, 'specimens': []}
            sample_orientations[sample] = (azimuth, dip, bed_dip_direction, bed_dip)
        else:
            if sample_orientations[sample] != (azimuth, dip, bed_dip_direction, bed_dip) and sample not in conflicts:
                conflicts.append(sample)
            if samples[sample]['site'] != site:
                in_sites = site_conflicts.setdefault(sample, [samples[sample]['site']])
                if site not in in_sites:
                    in_sites.append(site)
        site = samples[sample]['site']
        samples[sample]['specimens'].append((spec, protocol))
        sites.setdefault(site, []).append((spec, protocol))

        # measurements: one experiment per copy of a specimen
        experiment = name + '_' + protocol.replace(':', '_')
        experiments[experiment] = experiments.get(experiment, 0) + 1
        if experiments[experiment] > 1:
            experiment += '_{}'.format(experiments[experiment])
        written = [fit for fit in fits if not (fit.get('fitted') and fit['type'] == 'TAU1')]
        excluded, conflict = _col_excluded_steps(spec['steps'], fits if interpretations else [], treatments)
        if conflict:
            skip_conflicts.append(name)
        for k, step in enumerate(spec['steps']):
            kind, _, treat_temp, treat_ac_field, step_code = treatments[k]
            length = math.sqrt(step['x'] ** 2 + step['y'] ** 2 + step['z'] ** 2)
            moment, magnetization = _col_magnetization(spec, length)
            MeasRec = {'measurement': '{}-{}'.format(experiment, k + 1), 'experiment': experiment,
                       'specimen': name, 'sequence': str(len(MeasRecs) + 1), 'treat_step_num': str(k + 1),
                       'quality': 'b' if k in excluded else 'g', 'standard': 'u',
                       'treat_temp': treat_temp, 'treat_ac_field': treat_ac_field, 'meas_temp': 273.,
                       'method_codes': step_code + ':' + _COL_PROTOCOLS[kind], 'citations': citations,
                       'software_packages': version_num}
            if length > 0:  # a vector of length 0 has no direction
                dec, inc = _col_direction(step)[:2]
                MeasRec['dir_dec'], MeasRec['dir_inc'] = round(dec, 6), round(inc, 6)
            if moment is not None:
                MeasRec['magn_moment'] = moment
            if magnetization is not None:
                MeasRec['magn_volume'] = magnetization
            if step.get('visible') is False:
                MeasRec['description'] = 'hidden in Paleomagnetism.org'
            if user:
                MeasRec['analysts'] = user
            MeasRecs.append(MeasRec)

        # specimens: one record, or one per stored fit and coordinate system
        def step_range(indices):
            """the range of the treatments, and a note instead of it if they are of two types"""
            kinds = {treatments[k][0] for k in indices if treatments[k][4] != 'LT-NO'}
            if len(kinds) > 1:
                ranges = []
                for kind, label, unit in (('alternating', 'alternating field', 'mT'), ('thermal', 'thermal', '°C')):
                    values = [treatments[k][1] for k in indices
                              if treatments[k][0] == kind and treatments[k][4] != 'LT-NO']
                    ranges.append('{} {:g} to {:g} {}'.format(label, min(values), max(values), unit))
                return {}, ['steps over two demagnetization types, so no single step range: ' + ' and '.join(ranges)]
            kind = kinds.pop() if kinds else demag_type
            values = [treatments[k][2 if kind == 'thermal' else 3] for k in indices]
            if not values:
                return {'meas_step_unit': _COL_STEP_UNITS[kind]}, []
            return {'meas_step_min': min(values), 'meas_step_max': max(values),
                    'meas_step_unit': _COL_STEP_UNITS[kind]}, []

        volume = _col_volume(spec)
        base = {'specimen': name, 'sample': sample, 'experiments': experiment,
                'geologic_classes': classes([spec.get('geology')]), 'citations': citations}
        if volume:
            base['volume'] = volume * 1e-6  # m^3
        if _col_join([spec.get('lithology')]) or lithologies:
            base['lithologies'] = _col_join([spec.get('lithology')]) or lithologies
        if user:
            base['analysts'] = user
        specimen_notes = []
        if name in unreadable:
            specimen_notes.append('steps left out, as their labels give no treatment: ' + ', '.join(unreadable[name]))
        if not (interpretations and written):
            steps_range, range_notes = step_range(range(len(treatments)))
            SpecRec = dict(base, method_codes=protocol, **steps_range)
            if specimen_notes or range_notes:
                SpecRec['description'] = '; '.join(specimen_notes + range_notes)
            SpecRecs.append(SpecRec)
            continue
        components = []
        for fit in written:
            frame_directions = directions[fits.index(fit)]
            group = fit.get('group') or 'DEFAULT'
            count = components.count(group)
            components.append(group)
            if fit['type'] == 'TAU3':
                fit_code = 'DE-BFP'
            elif fit['anchored']:
                fit_code = 'DE-BFL-A'
            else:
                fit_code = 'DE-BFL'
            indices = _col_fit_steps(spec['steps'], fit)[0]
            steps_range, range_notes = step_range(indices)
            fit_protocol = _col_join(_COL_PROTOCOLS[treatments[k][0]] for k in indices) or protocol
            fit_notes = specimen_notes + range_notes
            if len(indices) < len(fit['steps']):
                if name not in unmatched:
                    unmatched.append(name)
                fit_notes.append('{} of the {} steps stored with the fit are not among the measurements'.format(
                    len(fit['steps']) - len(indices), len(fit['steps'])))
            if conflict:
                fit_notes.append('the fits of this specimen cannot be re-made from the measurements: a step '
                                 'left out of one fit is used by another, or steps with the same label cannot '
                                 'be told apart')
            FitRec = dict(base, dir_comp=group if count == 0 else '{}_{}'.format(group, count + 1),
                          dir_n_measurements=str(len(indices)), result_quality='g',
                          software_packages='Paleomagnetism.org {}'.format(fit.get('version') or '').strip(),
                          **steps_range)
            if _col_is_set(fit.get('MAD')):
                FitRec['dir_mad_anc' if fit['anchored'] else 'dir_mad_free'] = round(float(fit['MAD']), 4)
            center = fit['specimen'].get('centerMass')
            if fit_code == 'DE-BFL' and center and any(center.get(c) for c in 'xyz'):
                FitRec['dir_dang'] = round(pmag.angle(_col_direction(fit['specimen']['coordinates'])[:2],
                                                      _col_direction(center)[:2])[0], 4)
            fitted = [other for other in fits if other.get('fitted') and other['type'] == 'TAU1' and
                      other['steps'] == fit['steps'] and other.get('group') == fit.get('group')]
            frames = [(-1, 'specimen', 'DA-DIR')]
            if oriented:
                frames.append((0, 'geographic', 'DA-DIR-GEO'))
            if tilted:
                frames.append((100, 'tectonic', 'DA-DIR-TILT'))
            for tilt_correction, frame, frame_code in frames:
                SpecRec = dict(FitRec)
                dec, inc = frame_directions[frame]
                SpecRec['dir_dec'], SpecRec['dir_inc'] = round(dec, 4), round(inc, 4)
                SpecRec['dir_tilt_correction'] = str(tilt_correction)
                SpecRec['method_codes'] = ':'.join([fit_protocol, fit_code, frame_code])
                notes = []
                if fit['type'] == 'TAU3':
                    notes.append('pole to the best-fit plane ' + (
                        'through the origin' if fit['anchored'] else 'through the center of mass of the steps'))
                if fitted:
                    fdec, finc = directions[fits.index(fitted[0])][frame]
                    notes.append('direction on this plane fitted to a mean direction '
                                 '(McFadden and McElhinny, 1988): {:.1f} / {:.1f}'.format(fdec, finc))
                if fit.get('comment'):
                    notes.append(str(fit['comment']))
                notes += fit_notes
                if notes:
                    SpecRec['description'] = '; '.join(notes)
                SpecRecs.append(SpecRec)

    if not MeasRecs:
        print('no measurements found in the .col files')
        return False, 'no measurements found in the .col files'
    if conflicts:
        print('-W- {} sample(s) have specimens (or copies of a specimen) with different orientations or '
              'bedding: {}{}. The samples table holds the orientation of the first, so the geographic '
              'and tilt-corrected directions of the others do not follow from it (each sample is noted '
              'in its description).'.format(
                  len(conflicts), ', '.join(conflicts[:5]), ', ...' if len(conflicts) > 5 else ''))
    if site_conflicts:
        listed = ['{} ({})'.format(sample, ', '.join(in_sites)) for sample, in_sites in site_conflicts.items()]
        print('-W- {} sample(s) belong to more than one site: {}{}. The samples table holds the first '
              'site, so the specimens from the others are written in it (each sample is noted in its '
              'description). Give samp_con, or rename the specimens, to keep them apart.'.format(
                  len(listed), ', '.join(listed[:5]), ', ...' if len(listed) > 5 else ''))
    if unmatched:
        print('-W- in {} specimen(s) a step stored with a fit is not among the measurements, so the fit '
              'counts only the steps found (each fit is noted in its description): {}{}'.format(
                  len(unmatched), ', '.join(unmatched[:5]), ', ...' if len(unmatched) > 5 else ''))
    if skip_conflicts:
        print('-W- in {} specimen(s) a fit cannot be re-made from the measurements, because a step left '
              'out of one fit is used by another, or steps with the same label cannot be told apart '
              '(each fit is noted in its description): {}{}'.format(len(skip_conflicts), ', '.join(skip_conflicts[:5]),
                            ', ...' if len(skip_conflicts) > 5 else ''))

    SampRecs = []
    for sample, rec in samples.items():
        members = [spec for spec, _ in rec['specimens']]
        azimuth, dip, bed_dip_direction, bed_dip = sample_orientations[sample]
        SampRec = {'sample': sample, 'site': rec['site'], 'citations': citations,
                   'geologic_classes': classes([spec.get('geology') for spec in members]),
                   'method_codes': _col_join([code for _, protocol in rec['specimens'] for code in protocol.split(':')] +
                                             meth_code.split(':'))}
        for key, value in (('azimuth', azimuth), ('dip', dip), ('bed_dip_direction', bed_dip_direction),
                           ('bed_dip', bed_dip)):
            if value != "":
                SampRec[key] = value
        if _col_is_set(members[0].get('level')):
            SampRec['height'] = members[0]['level']
        position = _col_mean_position([(spec.get('latitude'), spec.get('longitude')) for spec in members])
        if position:
            SampRec['lat'], SampRec['lon'] = position
        if _col_join([spec.get('lithology') for spec in members]) or lithologies:
            SampRec['lithologies'] = _col_join([spec.get('lithology') for spec in members]) or lithologies
        if user:
            SampRec['analysts'] = user
        notes = []
        if sample in conflicts:
            notes.append('its specimens (or copies of a specimen) have different orientations or bedding; '
                         'this row has those of the first')
        if sample in site_conflicts:
            notes.append('also in site(s) {}, whose specimens of this sample are written in this site'.format(
                ', '.join(site_conflicts[sample][1:])))
        if notes:
            SampRec['description'] = '; '.join(notes)
        SampRecs.append(SampRec)

    SiteRecs = []
    for site, members in sites.items():
        specs = [spec for spec, _ in members]
        SiteRec = {'site': site, 'location': location, 'citations': citations,
                   'geologic_classes': classes([spec.get('geology') for spec in specs]),
                   'geologic_types': geologic_types,
                   'method_codes': _col_join(code for _, protocol in members for code in protocol.split(':'))}
        position = _col_mean_position([(spec.get('latitude'), spec.get('longitude')) for spec in specs])
        if position:
            SiteRec['lat'], SiteRec['lon'] = position
        if _col_join([spec.get('lithology') for spec in specs]) or lithologies:
            SiteRec['lithologies'] = _col_join([spec.get('lithology') for spec in specs]) or lithologies
        SiteRec.update(_col_ages([(spec.get('age'), spec.get('ageMin'), spec.get('ageMax')) for spec in specs]))
        SiteRecs.append(SiteRec)

    # one location holds all sites; locations that group them otherwise (e.g. for poles) can be added
    specs = [entry['spec'] for entry in copies]
    LocRec = {'location': location, 'location_type': location_type or _col_location_type(specs),
              'geologic_classes': classes([spec.get('geology') for spec in specs]),
              'method_codes': _col_join(code for entry in copies for code in entry['protocol'].split(':')),
              'citations': citations, 'description': 'All sites of the study'}
    if _col_join([spec.get('lithology') for spec in specs]) or lithologies:
        LocRec['lithologies'] = _col_join([spec.get('lithology') for spec in specs]) or lithologies
    positioned = [spec for spec in specs if _col_is_set(spec.get('latitude')) and _col_is_set(spec.get('longitude'))]
    if positioned:
        LocRec['lat_s'] = min(float(spec['latitude']) for spec in positioned)
        LocRec['lat_n'] = max(float(spec['latitude']) for spec in positioned)
        LocRec['lon_w'], LocRec['lon_e'] = _col_longitude_bounds([float(spec['longitude']) for spec in positioned])
    lows = [float(spec[k]) for spec in specs for k in ('ageMin', 'age') if _col_is_set(spec.get(k))]
    highs = [float(spec[k]) for spec in specs for k in ('ageMax', 'age') if _col_is_set(spec.get(k))]
    if lows:
        LocRec['age_low'] = min(lows)
    if highs:
        LocRec['age_high'] = max(highs)
    if lows or highs:
        LocRec['age_unit'] = 'Ma'
    LocRecs = [LocRec]

    con = cb.Contribution(output_dir_path, read_tables=[])

    con.add_magic_table_from_data(dtype='specimens', data=SpecRecs)
    con.add_magic_table_from_data(dtype='samples', data=SampRecs)
    con.add_magic_table_from_data(dtype='sites', data=SiteRecs)
    con.add_magic_table_from_data(dtype='locations', data=LocRecs)
    con.add_magic_table_from_data(dtype='measurements', data=MeasRecs)

    con.tables['specimens'].write_magic_file(custom_name=spec_file, dir_path=dir_path)
    con.tables['samples'].write_magic_file(custom_name=samp_file, dir_path=dir_path)
    con.tables['sites'].write_magic_file(custom_name=site_file, dir_path=dir_path)
    con.tables['locations'].write_magic_file(custom_name=loc_file, dir_path=dir_path)
    con.tables['measurements'].write_magic_file(custom_name=meas_file, dir_path=dir_path)

    return True, meas_file


### HUJI_magic conversion

def huji(magfile="", dir_path=".", input_dir_path="", datafile="", codelist="",
         meas_file="measurements.txt", spec_file="specimens.txt",
         samp_file="samples.txt", site_file="sites.txt", loc_file="locations.txt",
         user="", specnum=0, samp_con="1", labfield=0, phi=None, theta=None,
         location="", CR_cooling_times=None, noave=False):
    """
    Convert HUJI format file to MagIC file(s)

    Parameters
    ----------
    magfile : str
       input file name
    dir_path : str
        working directory, default "."
    input_dir_path : str
        input file directory IF different from dir_path, default ""
    datafile : str
       HUJI datafile with sample orientations, default ""
    codelist : str
        colon-delimited protocols, include all that apply
        see info below
    meas_file : str
        output measurement file name, default "measurements.txt"
    spec_file : str
        output specimen file name, default "specimens.txt"
    samp_file: str
        output sample file name, default "samples.txt"
    site_file : str
        output site file name, default "sites.txt"
    loc_file : str
        output location file name, default "locations.txt"
    user : str
        user name, default ""
    specnum : int
        number of characters to designate a specimen, default 0
    samp_con : str
        sample/site naming convention, default '1', see info below
    labfield : float
        dc lab field (in micro tesla)
    phi : float
        declination of the lab field in specimen coordinates, 0-360. When not
        given it is inferred from the data (the mean direction of the pTRMs
        gained at the in-field steps, the nearest coordinate axis when within
        15 degrees of it), with a warning; when it cannot be, 0 with theta
        -90, a field along -z as the HUJI laboratory applies it (the Tel
        Megiddo data of Shaar et al. and the generic_magic examples)
    theta : float
        inclination of the lab field, -90 - 90
    location : str
        location name, default "unknown"
    CR_cooling_times : list
        default None
        cooling times in [K/minutes] separated by comma,
        ordered at the same order as XXX.10,XXX.20 ...XX.70
    noave : bool
       do not average duplicate measurements, default False (so by default, DO average)

    Info
    --------
    Code list:
        AF:  af demag
        T: thermal including thellier but not trm acquisition
        N: NRM only
        TRM: trm acquisition
        ANI: anisotropy experiment
        CR: cooling rate experiment.
            The treatment coding of the measurement file should be: XXX.00,XXX.10, XXX.20 ...XX.70 etc. (XXX.00 is optional)
            where XXX in the temperature and .10,.20... are running numbers of the cooling rates steps.
            XXX.00 is optional zerofield baseline. XXX.70 is alteration check.
            syntax in sio_magic is: -LP CR xxx,yyy,zzz,.....xx
            where xx, yyy,zzz...xxx  are cooling time in [K/minutes], separated by comma, ordered at the same order as XXX.10,XXX.20 ...XX.70
            if you use a zerofield step then no need to specify the cooling rate for the zerofield

    Sample naming convention:
        [1] XXXXY: where XXXX is an arbitrary length site designation and Y
            is the single character sample designation.  e.g., TG001a is the
            first sample from site TG001.    [default]
        [2] XXXX-YY: YY sample from site XXXX (XXX, YY of arbitrary length)
        [3] XXXX.YY: YY sample from site XXXX (XXX, YY of arbitrary length)
        [4-Z] XXXX[YYY]:  YYY is sample designation with Z characters from site XXX
        [5] site name = sample name
        [6] site name entered in site_name column in the orient.txt format input file  -- NOT CURRENTLY SUPPORTED
        [7-Z] [XXX]YYY:  XXX is site designation with Z characters from samples  XXXYYY


    """

    # format and validate variables
    specnum = int(specnum)
    labfield = float(labfield) * 1e-6
    # not given: written as nan and inferred from the data
    infer_direction = phi in (None, "") or theta in (None, "")
    if infer_direction:
        phi, theta = np.nan, np.nan
    phi = float(phi)
    theta = float(theta)
    input_dir_path, dir_path = pmag.fix_directories(input_dir_path, dir_path)
    if magfile:
        try:
            fname = pmag.resolve_file_name(magfile, input_dir_path)
            infile = open(fname, 'r')
        except IOError as ex:
            print(ex)
            print("bad mag file name")
            return False, "bad mag file name"
    else:
        print("mag_file field is a required option")
        return False, "mag_file field is a required option"

    if specnum != 0:
        specnum = -specnum
    samp_con, Z, message = pmag.parse_samp_con(samp_con)
    if message:
        print(message)
        return False, message

    if codelist:
        codes = codelist.split(':')
    else:
        print(
            "-E- Must select experiment type (codelist/-LP, options are: [AF, T, ANI, TRM, CR])")
        return False, "Must select experiment type (codelist/-LP, options are: [AF, T, ANI, TRM, CR])"
    demag = ""
    if "AF" in codes:
        demag = 'AF'
        LPcode = "LP-DIR-AF"
    if "T" in codes:
        demag = "T"
        if not labfield:
            LPcode = "LP-DIR-T"
        if labfield:
            LPcode = "LP-PI-TRM"
        if "ANI" in codes:
            if not labfield:
                print("missing lab field option")
                return False, "missing lab field option"
            LPcode = "LP-AN-TRM"

    if "TRM" in codes:
        demag = "T"
        LPcode = "LP-TRM"
        # trm=1

    if "CR" in codes:
        demag = "T"
        # dc should be in the code
        if not labfield:
            print("missing lab field option")
            return False, "missing lab field option"

        LPcode = "LP-CR-TRM"  # TRM in different cooling rates
        if not CR_cooling_times:
            message = "a cooling rate experiment needs CR_cooling_times"
            print("-E- " + message)
            return False, message
        if isinstance(CR_cooling_times, str):
            CR_cooling_times = CR_cooling_times.split(",")
        CR_cooling_times = [str(cooling_time).strip() for cooling_time in CR_cooling_times]
        # the steps at one temperature differ only in their cooling rate: averaging
        # them as replicates would merge the experiment
        noave = True

    if not demag:
        message = "codelist {} has no step type this converter reads (AF, T, TRM or CR)".format(codelist)
        print("-E- " + message)
        return False, message

    version_num = pmag.get_version()

    # --------------------------------------
    # Read the file
    # Assumption:
    # 1. different lab protocolsa are in different files
    # 2. measurements are in the correct order
    # --------------------------------------

    Data = {}
    line_no = 0
    for line in infile.readlines():
        line_no += 1
        this_line_data = {}
        line_no += 1
        instcode = ""
        if len(line) < 2:
            continue
        if line[0] == "#":  # HUJI way of marking bad data points
            continue

        rec = line.strip('\n').split()
        specimen = rec[0]
        date = rec[2].split("/")
        hour = rec[3].split(":")
        treatment_type = rec[4]
        if treatment_type == "A" and demag != "AF":
            message = ("{}: step A {} of specimen {} is an alternating-field step; "
                       "convert alternating-field files with codelist='AF'".format(magfile, rec[5], rec[0]))
            print("-E- " + message)
            return False, message
        treatment = rec[5].split(".")
        dec_core = rec[6]
        inc_core = rec[7]
        moment_emu = float(rec[-1])

        if specimen not in list(Data.keys()):
            Data[specimen] = []

        # check duplicate treatments:
        # if yes, delete the first and use the second

        if len(Data[specimen]) > 0:
            if treatment == Data[specimen][-1]['treatment']:
                del(Data[specimen][-1])
                print("-W- Identical treatments in file %s magfile line %i: specimen %s, treatment %s ignoring the first. " %
                      (magfile, line_no, specimen, ".".join(treatment)))

        this_line_data = {}
        this_line_data['specimen'] = specimen
        this_line_data['date'] = date
        this_line_data['hour'] = hour
        this_line_data['treatment_type'] = treatment_type
        this_line_data['treatment'] = treatment
        this_line_data['dec_core'] = dec_core
        this_line_data['inc_core'] = inc_core
        this_line_data['moment_emu'] = moment_emu
        this_line_data['azimuth'] = ''
        this_line_data['dip'] = ''
        this_line_data['bed_dip_direction'] = ''
        this_line_data['bed_dip'] = ''
        this_line_data['lat'] = ''
        this_line_data['lon'] = ''
        this_line_data['volume'] = ''
        Data[specimen].append(this_line_data)
    infile.close()
    print("-I- done reading file %s" % magfile)

    if datafile:
        datafile = pmag.resolve_file_name(datafile, input_dir_path)
        if not os.path.isfile(datafile):
            print("-E- no such datafile: {}".format(datafile))
            return False, "no such datafile: {}".format(datafile)
        dinfile = open(datafile)
        for line in dinfile.readlines():
            data = line.split()
            if len(data) < 8 or data[0] == '':
                continue
            elif data[0] in list(Data.keys()):
                for i in range(len(Data[data[0]])):
                    Data[data[0]][i]['azimuth'] = data[1]
                    Data[data[0]][i]['dip'] = data[2]
                    try:
                        Data[data[0]][i]['bed_dip_direction'] = float(
                            data[3])+90
                    except ValueError:
                        Data[data[0]][i]['bed_dip_direction'] = ''
                    Data[data[0]][i]['bed_dip'] = data[4]
                    Data[data[0]][i]['lat'] = data[5]
                    Data[data[0]][i]['lon'] = data[6]
                    Data[data[0]][i]['volume'] = data[7]
            else:
                print(
                    "no specimen %s found in magnetometer data file when reading specimen orientation data file, or data file record for specimen too short" % data[0])
        dinfile.close()

    # --------------------------------------
    # Convert to MagIC
    # --------------------------------------

    specimens_list = list(Data.keys())
    specimens_list.sort()

    MeasRecs, SpecRecs, SampRecs, SiteRecs, LocRecs = [], [], [], [], []
    for specimen in specimens_list:
        for i in range(len(Data[specimen])):
            this_line_data = Data[specimen][i]
            methcode = ""
            MeasRec, SpecRec, SampRec, SiteRec, LocRec = {}, {}, {}, {}, {}
            specimen = this_line_data['specimen']
            if specnum != 0:
                sample = this_line_data['specimen'][:specnum]
            else:
                sample = this_line_data['specimen']
            site = pmag.parse_site(sample, samp_con, Z)
            if not location:
                location = site
            if specimen != "" and specimen not in [x['specimen'] if 'specimen' in list(x.keys()) else "" for x in SpecRecs]:
                SpecRec['specimen'] = specimen
                SpecRec['sample'] = sample
                SpecRecs.append(SpecRec)
            if sample != "" and sample not in [x['sample'] if 'sample' in list(x.keys()) else "" for x in SampRecs]:
                SampRec['sample'] = sample
                SampRec['site'] = site
                SampRec['azimuth'] = this_line_data['azimuth']
                SampRec['dip'] = this_line_data['dip']
                SampRec['bed_dip_direction'] = this_line_data['bed_dip_direction']
                SampRec['bed_dip'] = this_line_data['bed_dip']
                SampRecs.append(SampRec)
            if site != "" and site not in [x['site'] if 'site' in list(x.keys()) else "" for x in SiteRecs]:
                SiteRec['site'] = site
                SiteRec['location'] = location
                SiteRec['lat'] = this_line_data['lat']
                SiteRec['lon'] = this_line_data['lon']
                SiteRecs.append(SiteRec)
            if location != "" and location not in [x['location'] if 'location' in list(x.keys()) else "" for x in LocRecs]:
                LocRec['location'] = location
                LocRec['lat_n'] = this_line_data['lat']
                LocRec['lon_e'] = this_line_data['lon']
                LocRec['lat_s'] = this_line_data['lat']
                LocRec['lon_w'] = this_line_data['lon']
                LocRecs.append(LocRec)

            MeasRec['specimen'] = specimen
            MeasRec["meas_temp"] = '%8.3e' % (273)  # room temp in kelvin
            MeasRec["magn_moment"] = '%10.3e' % (
                float(this_line_data['moment_emu'])*1e-3)  # moment in Am^2 (from emu)
            # some files give declinations of 360 and more (e.g. 614.3)
            MeasRec["dir_dec"] = '%g' % (float(this_line_data['dec_core']) % 360)
            MeasRec["dir_inc"] = this_line_data['inc_core']

            date = this_line_data['date']
            hour = this_line_data['hour']
            if len(date[2]) < 4 and float(date[2]) >= 70:
                yyyy = "19"+date[2]
            elif len(date[2]) < 4 and float(date[2]) < 70:
                yyyy = "20"+date[2]
            else:
                yyyy = date[2]
            if len(date[0]) == 1:
                date[0] = "0"+date[0]
            if len(date[1]) == 1:
                date[1] = "0"+date[1]
            dt = ":".join([date[0], date[1], yyyy, hour[0], hour[1], "0"])
            local = pytz.timezone("America/New_York")
            naive = datetime.datetime.strptime(dt, "%m:%d:%Y:%H:%M:%S")
            local_dt = local.localize(naive, is_dst=None)
            utc_dt = local_dt.astimezone(pytz.utc)
            timestamp = utc_dt.strftime("%Y-%m-%dT%H:%M:%S")+"Z"

            MeasRec['analysts'] = user
            MeasRec["citations"] = "This study"
            MeasRec["instrument_codes"] = "HUJI-2G"
            MeasRec["quality"] = "g"
            MeasRec["meas_n_orient"] = "1"
            MeasRec["standard"] = "u"
            MeasRec["description"] = ""

            # ----------------------------------------
            # AF demag
            # do not support AARM yet
            # ----------------------------------------

            if demag == "AF":
                treatment_type = this_line_data['treatment_type']
                # demag in zero field
                if LPcode != "LP-AN-ARM":
                    MeasRec["treat_ac_field"] = '%8.3e' % (
                        float(this_line_data['treatment'][0])*1e-3)  # peak field in tesla
                    MeasRec["treat_dc_field"] = '0'
                    MeasRec["treat_dc_field_phi"] = '0'
                    MeasRec["treat_dc_field_theta"] = '0'
                    if treatment_type == "N":
                        methcode = "LP-DIR-AF:LT-NO"
                    elif treatment_type == "A":
                        methcode = "LP-DIR-AF:LT-AF-Z"
                    else:
                        print(
                            "ERROR in treatment field line %i... exiting until you fix the problem" % line_no)
                        print(this_line_data)
                        return False, "ERROR in treatment field line %i... exiting until you fix the problem" % line_no
                # AARM experiment
                else:
                    print("Don't support AARM in HUJI format yet. sorry... ")
                MeasRec["method_codes"] = methcode
                MeasRec["experiment"] = specimen + ":" + LPcode
                MeasRec["treat_step_num"] = "%i" % i
                MeasRec["description"] = ""

                MeasRecs.append(MeasRec)

            # ----------------------------------------
            # Thermal:
            # Thellier experiment: "IZ", "ZI", "IZZI", pTRM checks
            # Thermal demag
            # Thermal cooling rate experiment
            # Thermal NLT
            # ----------------------------------------

            if demag == "T":

                treatment = this_line_data['treatment']
                treatment_type = this_line_data['treatment_type']

                # ----------------------------------------
                # Thellier experimet
                # ----------------------------------------

                if LPcode == "LP-PI-TRM":  # Thelllier experiment
                    MeasRec["experiment"] = specimen + ":" + LPcode
                    methcode = LPcode
                    if treatment_type == "N" or ((treatment[1] == '0' or treatment[1] == '00') and float(treatment[0]) == 0):
                        LT_code = "LT-NO"
                        MeasRec["treat_dc_field_phi"] = '0'
                        MeasRec["treat_dc_field_theta"] = '0'
                        MeasRec["treat_dc_field"] = '0'
                        MeasRec["treat_temp"] = '273.'

                    elif treatment[1] == '0' or treatment[1] == '00':
                        LT_code = "LT-T-Z"
                        MeasRec["treat_dc_field_phi"] = '0'
                        MeasRec["treat_dc_field_theta"] = '0'
                        MeasRec["treat_dc_field"] = '%8.3e' % (0)
                        MeasRec["treat_temp"] = '%8.3e' % (
                            float(treatment[0])+273.)  # temp in kelvin

                        # check if this is ZI or IZ:
                        #  check if the same temperature already measured:
                        methcode = "LP-PI-TRM:LP-PI-TRM-ZI"
                        for j in range(0, i):
                            if Data[specimen][j]['treatment'][0] == treatment[0]:
                                if Data[specimen][j]['treatment'][1] == '1' or Data[specimen][j]['treatment'][1] == '10':
                                    methcode = "LP-PI-TRM:LP-PI-TRM-IZ"
                                else:
                                    methcode = "LP-PI-TRM:LP-PI-TRM-ZI"

                    elif treatment[1] == '1' or treatment[1] == '10':
                        LT_code = "LT-T-I"
                        # labfield in tesla (convert from microT)
                        MeasRec["treat_dc_field"] = '%8.3e' % (labfield)
                        MeasRec["treat_dc_field_phi"] = '%7.1f' % (
                            phi)  # labfield phi
                        MeasRec["treat_dc_field_theta"] = '%7.1f' % (
                            theta)  # labfield theta
                        MeasRec["treat_temp"] = '%8.3e' % (
                            float(treatment[0])+273.)  # temp in kelvin

                        # check if this is ZI or IZ:
                        #  check if the same temperature already measured:
                        methcode = "LP-PI-TRM:LP-PI-TRM-IZ"
                        for j in range(0, i):
                            if Data[specimen][j]['treatment'][0] == treatment[0]:
                                if Data[specimen][j]['treatment'][1] == '0' or Data[specimen][j]['treatment'][1] == '00':
                                    methcode = "LP-PI-TRM:LP-PI-TRM-ZI"
                                else:
                                    methcode = "LP-PI-TRM:LP-PI-TRM-IZ"
                    elif treatment[1] == '2' or treatment[1] == '20':
                        LT_code = "LT-PTRM-I"
                        # labfield in tesla (convert from microT)
                        MeasRec["treat_dc_field"] = '%8.3e' % (labfield)
                        MeasRec["treat_dc_field_phi"] = '%7.1f' % (
                            phi)  # labfield phi
                        MeasRec["treat_dc_field_theta"] = '%7.1f' % (
                            theta)  # labfield theta
                        MeasRec["treat_temp"] = '%8.3e' % (
                            float(treatment[0])+273.)  # temp in kelvin
                        methcode = "LP-PI-TRM:LP-PI-TRM-IZ"

                    else:
                        print(
                            "ERROR in treatment field line %i... exiting until you fix the problem" % line_no)
                        return False, "ERROR in treatment field line %i... exiting until you fix the problem" % line_no
                    MeasRec["method_codes"] = LT_code+":"+methcode
                    MeasRec["treat_step_num"] = "%i" % i
                    MeasRec["description"] = ""
                    MeasRecs.append(MeasRec)

                # ----------------------------------------
                # demag experimet
                # ----------------------------------------

                if LPcode == "LP-DIR-T":
                    MeasRec["experiment"] = specimen + ":" + LPcode
                    methcode = LPcode
                    if treatment_type == "N":
                        LT_code = "LT-NO"
                    else:
                        LT_code = "LT-T-Z"
                        methcode = LPcode+":"+"LT-T-Z"
                    MeasRec["treat_dc_field_phi"] = '0'
                    MeasRec["treat_dc_field_theta"] = '0'
                    MeasRec["treat_dc_field"] = '%8.3e' % (0)
                    MeasRec["treat_temp"] = '%8.3e' % (
                        float(treatment[0])+273.)  # temp in kelvin
                    MeasRec["method_codes"] = LT_code+":"+methcode
                    MeasRec["treat_step_num"] = "%i" % i
                    MeasRec["description"] = ""
                    MeasRecs.append(MeasRec)
                    # continue

                # ----------------------------------------
                # ATRM measurements
                # The direction of the magnetization is used to determine the
                # direction of the lab field.
                # ----------------------------------------

                if LPcode == "LP-AN-TRM":
                    MeasRec["experiment"] = specimen + ":" + LPcode
                    methcode = LPcode

                    if float(treatment[1]) == 0:
                        MeasRec["method_codes"] = "LP-AN-TRM:LT-T-Z"
                        MeasRec["treat_dc_field_phi"] = '0'
                        MeasRec["treat_dc_field_theta"] = '0'
                        MeasRec["treat_temp"] = '%8.3e' % (
                            float(treatment[0])+273.)  # temp in kelvin
                        MeasRec["treat_dc_field"] = '0'
                    else:
                        if float(treatment[1]) == 7:
                            # alteration check
                            methcode = "LP-AN-TRM:LT-PTRM-I"
                            MeasRec["treat_step_num"] = '7'  # -z
                        else:
                            MeasRec["method_codes"] = "LP-AN-TRM:LT-T-I"
                            inc = float(MeasRec["dir_inc"])
                            dec = float(MeasRec["dir_dec"])
                            if abs(inc) < 45 and (dec < 45 or dec > 315):  # +x
                                tdec, tinc = 0, 0
                                MeasRec["treat_step_num"] = '1'
                            if abs(inc) < 45 and (dec < 135 and dec > 45):
                                tdec, tinc = 90, 0
                                MeasRec["treat_step_num"] = '2'  # +y
                            if inc > 45:
                                tdec, tinc = 0, 90
                                MeasRec["treat_step_num"] = '3'  # +z
                            if abs(inc) < 45 and (dec < 225 and dec > 135):
                                tdec, tinc = 180, 0
                                MeasRec["treat_step_num"] = '4'  # -x
                            if abs(inc) < 45 and (dec < 315 and dec > 225):
                                tdec, tinc = 270, 0
                                MeasRec["treat_step_num"] = '5'  # -y
                            if inc < -45:
                                tdec, tinc = 0, -90
                                MeasRec["treat_step_num"] = '6'  # -z

                        MeasRec["treat_dc_field_phi"] = '%7.1f' % (tdec)
                        MeasRec["treat_dc_field_theta"] = '%7.1f' % (tinc)
                        MeasRec["treat_temp"] = '%8.3e' % (
                            float(treatment[0])+273.)  # temp in kelvin
                        MeasRec["treat_dc_field"] = '%8.3e' % (labfield)
                    MeasRec["description"] = ""
                    MeasRecs.append(MeasRec)
                    # continue

                # ----------------------------------------
                # NLT measurements
                # or TRM acquisistion experiment
                # ----------------------------------------

                if LPcode == "LP-TRM":
                    MeasRec["experiment"] = specimen + ":" + LPcode
                    MeasRec["method_codes"] = "LP-TRM:LT-T-I"
                    if float(treatment[1]) == 0:
                        labfield = 0
                    else:
                        labfield = float(float(treatment[1]))*1e-6
                    MeasRec["treat_temp"] = '%8.3e' % (
                        float(treatment[0])+273.)  # temp in kelvin
                    # labfield in tesla (convert from microT)
                    MeasRec["treat_dc_field"] = '%8.3e' % (labfield)
                    MeasRec["treat_dc_field_phi"] = '%7.1f' % (
                        phi)  # labfield phi
                    MeasRec["treat_dc_field_theta"] = '%7.1f' % (
                        theta)  # labfield theta
                    MeasRec["treat_step_num"] = "%i" % i
                    MeasRec["description"] = ""
                    MeasRecs.append(MeasRec)
                    # continue

                # ----------------------------------------
                # Cooling rate experiments
                # ----------------------------------------

                if LPcode == "LP-CR-TRM":
                    MeasRec["experiment"] = specimen + ":" + LPcode
                    MeasRec["treat_temp"] = '%8.3e' % (
                        float(treatment[0])+273.)  # temp in kelvin
                    if treatment_type == "N" or len(treatment) == 1 or treatment[1][0] == '0':
                        # NRM, or the optional zero-field baseline XXX.00
                        index = 0
                        if float(treatment[0]) == 0:
                            meas_type = "LT-NO:LP-CR-TRM"
                        else:
                            meas_type = "LT-T-Z:LP-CR-TRM"
                        MeasRec["treat_dc_field"] = '0'
                        MeasRec["treat_dc_field_phi"] = '0'
                        MeasRec["treat_dc_field_theta"] = '0'
                    else:
                        index = int(treatment[1][0])
                        if index != 7 and index > len(CR_cooling_times):
                            message = "specimen {} has step {} but only {} CR_cooling_times were given".format(
                                specimen, ".".join(treatment), len(CR_cooling_times))
                            print("-E- " + message)
                            return False, message
                        if index == 7:  # alteration check as final measurement
                            meas_type = "LT-PTRM-I:LP-CR-TRM"
                            CR_cooling_time = CR_cooling_times[-1]
                        else:
                            meas_type = "LT-T-I:LP-CR-TRM"
                            CR_cooling_time = CR_cooling_times[index-1]
                        # labfield in tesla (convert from microT)
                        MeasRec["treat_dc_field"] = '%8.3e' % (labfield)
                        MeasRec["treat_dc_field_phi"] = '%7.1f' % (
                            phi)  # labfield phi
                        MeasRec["treat_dc_field_theta"] = '%7.1f' % (
                            theta)  # labfield theta
                        MeasRec["description"] = "cooling_rate" + \
                            ":"+CR_cooling_time+":"+"K/min"
                    MeasRec["method_codes"] = meas_type
                    MeasRec["treat_step_num"] = "%i" % index
                    #MeasRec["description"]="%.1f minutes per cooling time"%int(CR_cooling_time)
                    MeasRecs.append(MeasRec)
                    # continue

    if infer_direction:
        _fill_lab_field_direction(MeasRecs, os.path.basename(magfile), fallback=(0., -90.))
    MeasOuts = pmag.measurements_methods3(MeasRecs, noave)
    _fill_required_codes(SpecRecs, SampRecs, MeasOuts)
    con = cb.Contribution(dir_path, read_tables=[])

    con.add_magic_table_from_data(dtype='specimens', data=SpecRecs)
    con.add_magic_table_from_data(dtype='samples', data=SampRecs)
    con.add_magic_table_from_data(dtype='sites', data=SiteRecs)
    con.add_magic_table_from_data(dtype='locations', data=LocRecs)
    con.add_magic_table_from_data(dtype='measurements', data=MeasOuts)

    con.tables['specimens'].write_magic_file(custom_name=spec_file,dir_path=dir_path)
    con.tables['samples'].write_magic_file(custom_name=samp_file,dir_path=dir_path)
    con.tables['sites'].write_magic_file(custom_name=site_file,dir_path=dir_path)
    con.tables['locations'].write_magic_file(custom_name=loc_file,dir_path=dir_path)
    con.tables['measurements'].write_magic_file(custom_name=meas_file,dir_path=dir_path)

    return True, meas_file


### HUJI_sample_magic conversion

def huji_sample(orient_file, meths='FS-FD:SO-POM:SO-SUN', location_name='unknown',
                samp_con="1", ignore_dip=True, data_model_num=3,
                samp_file="samples.txt", site_file="sites.txt",
                dir_path=".", input_dir_path=""):
    """
    Convert HUJI sample file to MagIC file(s)

    The columns of the file are the sample name, azimuth (already corrected for
    declination) and dip, the strike and dip of the bedding, latitude and
    longitude.

    By default the samples get azimuth 0 and dip 0, because the directions of
    the older HUJI measurement files (two pairs of declination and inclination)
    appear to be in geographic coordinates already: those of magdelkrum.txt
    group better by site without the orientation of the samples. With
    ignore_dip=False they get the azimuth and 90 - dip (orientation convention 3
    of pmag.orient); that the dip of the file is a hade has not been confirmed,
    and huji(datafile=) writes the dip as it is in the file.

    Parameters
    ----------
    orient_file : str
        input file name
    meths : str
       colon-delimited sampling methods, default FS-FD:SO-POM:SO-SUN
       for more options, see info below
    location : str
        location name, default "unknown"
    samp_con : str
        sample/site naming convention, default '1', see info below
    ignore_dip : bool
        if True, do not use the azimuth and dip of the file: the samples get
        azimuth 0, dip 0 and SO-NO in place of the orientation codes (SO-) of
        meths, for measurement files whose directions are already in
        geographic coordinates, which the orientation would rotate a second
        time. Default True; give False for directions in specimen coordinates
    data_model_num : int
        MagIC data model 2 or 3, default 3
    samp_file : str
        sample file name to output (default : samples.txt)
    site_file : str
        site file name to output (default : site.txt)
    dir_path : str
        output directory, default "."
    input_dir_path : str
        input file directory IF different from dir_path, default ""

    Returns
    --------
    type - Tuple : (True or False indicating if conversion was successful, file name written)

    Info
    --------
    Sampling method codes:
        FS-FD field sampling done with a drill
        FS-H field sampling done with hand samples
        FS-LOC-GPS  field location done with GPS
        FS-LOC-MAP  field location done with map
        SO-POM   a Pomeroy orientation device was used
        SO-ASC   an ASC orientation device was used
        SO-MAG   orientation with magnetic compass

     Sample naming convention:
        [1] XXXXY: where XXXX is an arbitrary length site designation and Y
            is the single character sample designation.  e.g., TG001a is the
            first sample from site TG001.    [default]
        [2] XXXX-YY: YY sample from site XXXX (XXX, YY of arbitrary length)
        [3] XXXX.YY: YY sample from site XXXX (XXX, YY of arbitrary length)
        [4-Z] XXXX[YYY]:  YYY is sample designation with Z characters from site XXX
        [5] site name = sample name
        [6] site name entered in site_name column in the orient.txt format input file  -- NOT CURRENTLY SUPPORTED
        [7-Z] [XXX]YYY:  XXX is site designation with Z characters from samples  XXXYYY


    """

    samp_con, Z, message = pmag.parse_samp_con(samp_con)
    if message:
        print(message)
        return False, message

    if ignore_dip:
        meths = ':'.join([code for code in meths.split(':') if code and not code.startswith('SO-')]
                         + ['SO-NO'])
        print('-W- the samples get azimuth 0 and dip 0 (SO-NO): the measured directions are taken to be in '
              'geographic coordinates already. If they are in specimen coordinates, use ignore_dip=False (-Iso)')

    version_num = pmag.get_version()
    if data_model_num == 2:
        loc_col = "er_location_name"
        site_col = "er_site_name"
        samp_col = "er_sample_name"
        citation_col = "er_citation_names"
        class_col = "site_class"
        lithology_col = "site_lithology"
        definition_col = "site_definition"
        type_col = "site_type"
        sample_bed_dip_direction_col = "sample_bed_dip_direction"
        sample_bed_dip_col = "sample_bed_dip"
        site_bed_dip_direction_col = "site_bed_dip_direction"
        site_bed_dip_col = "site_bed_dip"
        sample_dip_col = "sample_dip"
        sample_az_col = "sample_azimuth"
        sample_lat_col = "sample_lat"
        sample_lon_col = "sample_lon"
        site_lat_col = "site_lat"
        site_lon_col = "site_lon"
        meth_col = "magic_method_codes"
        software_col = "magic_software_packages"
    else:
        loc_col = "location"
        site_col = "site"
        samp_col = "sample"
        citation_col = "citations"
        class_col = "geologic_classes"
        lithology_col = "lithologies"
        definition_col = ""  # site_definition has no equivalent in data model 3
        type_col = "geologic_types"
        sample_bed_dip_direction_col = 'bed_dip_direction'
        sample_bed_dip_col = 'bed_dip'
        site_bed_dip_direction_col = 'bed_dip_direction'
        site_bed_dip_col = "bed_dip"
        sample_dip_col = "dip"
        sample_az_col = "azimuth"
        sample_lat_col = "lat"
        sample_lon_col = "lon"
        site_lat_col = "lat"
        site_lon_col = "lon"
        meth_col = "method_codes"
        software_col = "software_packages"

    input_dir_path, dir_path = pmag.fix_directories(input_dir_path, dir_path)
    samp_file = pmag.resolve_file_name(samp_file, dir_path)
    site_file = pmag.resolve_file_name(site_file, dir_path)
    orient_file = pmag.resolve_file_name(orient_file, input_dir_path)
    print("-I- reading in: {}".format(orient_file))
    #
    # read in file to convert
    #
    try:
        with open(orient_file, 'r') as azfile:
            AzDipDat = azfile.readlines()
    except OSError as ex:
        print("-W- Could not read {}: {}".format(orient_file, ex))
        return False, "Could not read {}: {}".format(orient_file, ex)
    SampOut = []
    SiteOut = []
    for line in AzDipDat[1:]:
        orec = line.split()
        if len(orec) > 1:
            labaz, labdip = pmag.orient(float(orec[1]), float(orec[2]), '3')
            SampRec = {}
            SiteRec = {}
            if data_model_num == 2:
                # in data model 3 the location of a sample is in the sites table
                SampRec[loc_col] = location_name
            SampRec[citation_col] = "This study"
            SiteRec[loc_col] = location_name
            SiteRec[citation_col] = "This study"
            SiteRec[class_col] = ""
            SiteRec[lithology_col] = ""
            SiteRec[type_col] = ""
            if definition_col:
                SiteRec[definition_col] = "s"
    #
    # parse information common to all orientation methods
    #
            SampRec[samp_col] = orec[0]
            # the file gives the strike; the dip is to its right (right-hand rule)
            bed_dip_dir = '%7.1f' % ((float(orec[3]) + 90.) % 360.)
            SampRec[sample_bed_dip_direction_col] = bed_dip_dir
            SampRec[sample_bed_dip_col] = orec[4]
            SiteRec[site_bed_dip_direction_col] = bed_dip_dir
            SiteRec[site_bed_dip_col] = orec[4]
            if not ignore_dip:
                SampRec[sample_dip_col] = '%7.1f' % (labdip)
                SampRec[sample_az_col] = '%7.1f' % (labaz)
            else:
                SampRec[sample_dip_col] = '0'
                SampRec[sample_az_col] = '0'
            SampRec[sample_lat_col] = orec[5]
            SampRec[sample_lon_col] = orec[6]
            SiteRec[site_lat_col] = orec[5]
            SiteRec[site_lon_col] = orec[6]
            SampRec[meth_col] = meths
            # parse out the site name
            site = pmag.parse_site(orec[0], samp_con, Z)
            SampRec[site_col] = site
            SampRec[software_col] = version_num
            SiteRec[site_col] = site
            SiteRec[software_col] = version_num
            SampOut.append(SampRec)
            # one row per site, from its first sample
            if site not in [rec[site_col] for rec in SiteOut]:
                SiteOut.append(SiteRec)
    if data_model_num == 2:
        pmag.magic_write(samp_file, SampOut, "er_samples")
        pmag.magic_write(site_file, SiteOut, "er_sites")
    else:
        pmag.magic_write(samp_file, SampOut, "samples")
        pmag.magic_write(site_file, SiteOut, "sites")

    print("Sample info saved in ", samp_file)
    print("Site info saved in ", site_file)
    return True, samp_file


### IODP_dscr_magic conversion
def iodp_dscr_lore(dscr_file,dscr_ex_file="", dir_path=".", input_dir_path="",volume=None,noave=False,
                   meas_file="measurements.txt", offline_meas_file="",spec_file="specimens.txt"):
    """
    Convert IODP discrete measurement files into MagIC file(s). This program
    assumes that you have created the specimens, samples, sites and location
    files using convert_2_magic.iodp_samples_csv from files downloaded from the LIMS online
    repository and that all samples are in that file.

    If there are offline treatments, you will also need the extended version of the SRM discrete
    download file from LORE.

    Parameters
    ----------
    dscr_file : str
        input csv file downloaded from LIMS online repository
    dscr_ex_file : str
        input extended csv file downloaded from LIMS online repository
    dir_path : str
        output directory, default "."
    input_dir_path : str
        input file directory IF different from dir_path, default ""
    meas_file : str
        output measurement file name, default "measurements.txt"
    offline_meas_file : str
        output measurement file for offline measurements , default "". must be specified if dscr_ex_file supplied
    spec_file : str
        specimens file name created by, for example, convert_2_magic.iodp_samples_csv, default "specimens.txt"
        file should already be in dir_path
    volume : float
        volume in cm^3 by which the intensities are multiplied to get the moments. Default None: the
        volume LIMS used for the intensities, i.e. moment / intensity in the file (8.00 cm^3 for the
        U999A example; the so-called "Japanese" cubes have a volume of 7cc), or else the volume in the
        specimens table. A given volume is used even if LIMS used another one, with a warning
    noave : Boolean
         if False, average replicate measurements

    Returns
    --------
    type - Tuple : (True or False indicating if conversion was successful, meas_file name written)
    """
    # initialize defaults
    version_num = pmag.get_version()
    # format variables
    input_dir_path, output_dir_path = pmag.fix_directories(input_dir_path, dir_path)
    meas_reqd_columns=['specimen','measurement','experiment','sequence','quality','method_codes',\
                       'instrument_codes','citations',\
                       'treat_temp','treat_ac_field','treat_dc_field',\
                      'treat_dc_field_phi','treat_dc_field_theta','meas_temp',\
                      'dir_dec','dir_inc','magn_moment','magn_volume',\
                       'description','timestamp','software_packages',\
                       'external_database_ids','treat_step_num','meas_n_orient']
    dscr_file = pmag.resolve_file_name(dscr_file, input_dir_path)
    if not os.path.isfile(dscr_file):
        print('-W- input file not found:', dscr_file)
        return False, 'input file not found: ' + dscr_file
    if dscr_ex_file:dscr_ex_file = pmag.resolve_file_name(dscr_ex_file, input_dir_path)
    spec_file = pmag.resolve_file_name(spec_file, dir_path)
    # just in case, check if the specimen file is in the input directory instead
    if not os.path.exists(spec_file):
        spec_file = pmag.resolve_file_name(os.path.split(spec_file)[1], input_dir_path)
    if not os.path.exists(spec_file):
        print('-W- specimens table not found:', spec_file)
        print('you must download and process the samples table from LORE before importing an SRM discrete file')
        print('see convert_2_magic.iodp_samples_csv for help')
        return False, "you must download and process the samples table from LORE before importing an SRM discrete file"
    specimens_df=pd.read_csv(spec_file,sep='\t',header=1)
    if len(specimens_df)==0:
        print ('you must download and process the samples table from LORE prior to using this')
        print ('see convert_2_magic.iodp_samples_csv for help')
        return False, ""
    LORE_specimens=list(specimens_df.specimen.unique())
    in_df=pd.read_csv(dscr_file)
    in_df.columns=[iodp_header_label(col) for col in in_df.columns]
    lore_columns=['Timestamp (UTC)','Treatment Type','Treatment Value','Test No.','Comments',
                  'Declination background & drift corrected (deg)',
                  'Inclination background & drift corrected (deg)',
                  'Intensity background & drift corrected (A/m)']
    missing=[col for col in lore_columns if col not in in_df.columns]
    if missing:
        print('-W- missing columns:', missing)
        return False, 'Could not find the LORE columns {} in {}; for older LIMS files use convert_2_magic.iodp_srm'.format(missing, dscr_file)
    in_df['offline_treatment']=""
    if dscr_ex_file:
        ex_df=pd.read_csv(dscr_ex_file)
        ex_df['Test No.']=ex_df['test test_number']
        ex_df['offline_treatment']=ex_df['comments']
        ex_df=ex_df[['Test No.','offline_treatment']]
        in_df=in_df.merge(ex_df,on='Test No.')
        in_df['offline_treatment']=in_df['offline_treatment_y']
        in_df['offline_treatment'] = in_df['offline_treatment'].astype(object).fillna("")
    in_df.drop_duplicates(inplace=True)
    if len(in_df)==0:
        print ('you must download a csv file from the LIMS database and place it in your input_dir_path')
        return False, ""
    in_df.drop_duplicates(subset='Test No.',inplace=True)
    # keep the order of measurement (test numbers are not always in that
    # order), so that only consecutive measurements at the same step are averaged
    in_df.sort_values(by='Timestamp (UTC)',key=pd.to_datetime,kind='stable',inplace=True)
    in_df.reset_index(inplace=True)
    in_df['sequence']=range(1,len(in_df)+1)
    measurements_df=pd.DataFrame(columns=meas_reqd_columns)
    meas_out = os.path.join(output_dir_path, meas_file)
    if offline_meas_file:
        offline_meas_out = os.path.join(output_dir_path, offline_meas_file)
    if dscr_ex_file and not offline_meas_file:
        print ("You must specify an output file for the offline measurements with dscr_ex_file")
        return False, ""
    srm_specimens=_iodp_specimens_in_table(in_df,specimens_df)
    for spec in list(srm_specimens.unique()):
        if spec not in LORE_specimens:
            print (' -W- ',spec, ' not found in specimens table ')
            print ( 'check your sample name or add to specimens table by hand\n')
    # set up defaults
    measurements_df['specimen']=srm_specimens
    measurements_df['comment']=in_df['Comments'] # temporary column
    measurements_df['offline_treatment']=in_df['offline_treatment']
    measurements_df['sequence']=in_df['sequence']
    measurements_df['offline_list']=""
    measurements_df['quality']='g'
    measurements_df['citations']='This study'
    measurements_df['meas_temp']=273
    measurements_df['software_packages']=version_num
    measurements_df["treat_temp"] = '%8.3e' % (273)  # room temp in kelvin
    measurements_df["meas_temp"] = '%8.3e' % (273)  # room temp in kelvin
    measurements_df['meas_n_orient']=1 # at least one orientation
    measurements_df["treat_ac_field"] = '0'
    measurements_df["treat_dc_field"] = '0'
    measurements_df["treat_dc_field_phi"] = '0'
    measurements_df["treat_dc_field_theta"] = '0'
    measurements_df["treat_dc_field"] = measurements_df["treat_dc_field"].astype(object)
    measurements_df["treat_step_num"] = '1'
    measurements_df["standard"] = 'u'  # assume all data are "good"
    measurements_df["dir_csd"] = '0'  # assume all data are "good"
    measurements_df["method_codes"] = 'LT-NO' # assume all are NRMs
    measurements_df['instrument_codes']="IODP-SRM" # assume all measurements on shipboard 2G
    measurements_df['timestamp']=pd.to_datetime(\
                               in_df['Timestamp (UTC)']).dt.strftime("%Y-%m-%dT%H:%M:%S")+'Z'
    measurements_df['dir_dec']=in_df['Declination background & drift corrected (deg)'] # declination
    measurements_df['dir_inc']=in_df['Inclination background & drift corrected (deg)'] # inclination
    measurements_df['magn_volume']=in_df['Intensity background & drift corrected (A/m)'] # magnetization
    measurements_df['magn_moment']=measurements_df['magn_volume']*_iodp_cube_volume(
        in_df,srm_specimens,specimens_df,volume,os.path.basename(dscr_file)) # moment in Am^2
    measurements_df['description']=in_df['Treatment Type'] # temporary column
    measurements_df['treat_ac_field']=in_df['Treatment Value']*1e-3 # assume all treatments are AF
    measurements_df.loc[measurements_df['description']=='IN-LINE AF DEMAG',\
                        'method_codes']='LT-AF-Z'
    measurements_df.loc[measurements_df['description']=='IN-LINE AF DEMAG',\
                        'instrument_codes']='IODP-SRM:IODP-SRM-AF'
    measurements_df['external_database_ids']='LORE['+in_df['Test No.'].astype('str')+']'
    measurements_df = measurements_df.astype(object).fillna("")
    measurements_df.sort_values(by='sequence',inplace=True)
    if dscr_ex_file:
        meas_df=measurements_df[measurements_df.offline_treatment==""] # all the records with no offline treatments
        offline_df=pd.DataFrame(columns=meas_df.columns) # make a container for offline measurements
        arm_df=measurements_df[measurements_df['offline_treatment'].str.contains('ARM')]
        if len(arm_df)>0: # there are ARM treatment steps
           arm_df['offline_list']=arm_df['offline_treatment'].str.split(":")
           arm_list=arm_df.specimen.unique()
           for spc in arm_list: # get all the ARM treated specimens
               spc_df=arm_df[arm_df.specimen.str.match(spc)] # get all the measurements for this specimen
               seq_no=spc_df[spc_df.specimen.str.match(spc)].sequence.values[0] # get the sequence number of the ARM step
               end_seq_no=spc_df[spc_df.specimen.str.match(spc)].sequence.values[-1] # get the sequence number of the last ARM demag step
               arm_df.loc[arm_df.sequence==seq_no,'method_codes']='LT-AF-I:LP-ARM-AFD' # label the ARM record
               arm_df.loc[arm_df.sequence==seq_no,'experiment']=spc+'_LT-AF-I_LT-AF-Z_LP-ARM-AFD' # label the ARM record
               arm_df.loc[arm_df.sequence==seq_no,'treat_ac_field']=arm_df['offline_list'].str.get(1).astype('float')*1e-3 # AF peak field in mT converted to tesla
               arm_df.loc[arm_df.sequence==seq_no,'treat_dc_field']=arm_df['offline_list'].str.get(2).astype('float')*1e-3 # AF peak field in mT converted to tesla
               arm_df.loc[arm_df.sequence==seq_no,'instrument_codes']='IODP-SRM:IODP-DTECH'
               arm_df.loc[(arm_df.specimen.str.match(spc)) &
                          (arm_df.sequence>seq_no) &
                          (arm_df.sequence<=end_seq_no),'method_codes']= 'LT-AF-Z:LP-ARM-AFD'
               arm_df.loc[(arm_df.specimen.str.match(spc)) &
                          (arm_df.sequence>seq_no) &
                          (arm_df.sequence<=end_seq_no),'experiment']= spc+'LT-AF-I_LT-AF-Z_LP-ARM-AFD'
               arm_df.loc[(arm_df.specimen.str.match(spc)) &
                          (arm_df.sequence>seq_no) &
                          (arm_df.sequence<=end_seq_no),'instrument_codes']= 'IODP-SRM:IODP-SRM-AF'
           strings=[]
           for i in range(len(arm_df)):strings.append(str(i))
           arm_df['measurement']=arm_df['experiment']+strings
           arm_df['description']=arm_df['offline_treatment']
           offline_df=pd.concat([offline_df,arm_df])  # put the arm data into the offline dataframe
        irm_in_df=measurements_df[measurements_df['offline_treatment'].str.contains('IRM')]
        if len(irm_in_df)>0: # there are IRM treatment steps
           irm_in_df['offline_list']=irm_in_df['offline_treatment'].str.split(":")
           irm_list=irm_in_df.specimen.unique()
           irm_out_df=pd.DataFrame(columns=irm_in_df.columns) # make an output container
           for spc in irm_list: # get all the IRM treated specimens
               # first do IRM acquisition steps
               spc_df=irm_in_df[irm_in_df.specimen.str.match(spc)] # get all the measurements for this specimen
               spc_acq_df=spc_df[spc_df.treat_ac_field==0] # IRM acquisition step
               spc_acq_df['method_codes']='LT-IRM:LP-IRM' # label the IRM records
               spc_acq_df['experiment']=spc+'_LT-IRM_LP-IRM' # label the IRM experiment
               spc_acq_df['treat_dc_field']=spc_acq_df['offline_list'].str.get(1).astype('float')*1e-3 # IRM field in mT converted to tesla
               spc_acq_df['instrument_codes']='IODP-SRM:IODP-IM-10'
               # do the AF demag of the IRM
               sirm_seq_no=spc_acq_df[spc_acq_df.specimen.str.match(spc)].sequence.values[-1] # get the sequence number of the last IRM step
               spc_afd_df=spc_df[(spc_df.treat_ac_field!=0)] #
               spc_afd_df['method_codes']= 'LP-IRM:LP-IRM-AFD'
               spc_afd_df['experiment']= spc+'LP-IRM:LP-IRM-AFD'
               spc_afd_df['instrument_codes']= 'IODP-SRM:IODP-SRM-AFD'
               irm_out_df=pd.concat([irm_out_df,spc_acq_df,spc_afd_df])
           strings=[]
           for i in range(len(irm_out_df)):strings.append(str(i))
           irm_out_df['measurement']=irm_out_df['experiment']+strings
           irm_out_df['description']=irm_out_df['offline_treatment']
           offline_df=pd.concat([offline_df,irm_out_df])  # put the irm data into the offline dataframe
    if dscr_ex_file:
        offline_df.drop(columns=['offline_list'],inplace=True)
        offline_df.drop(columns=['offline_treatment'],inplace=True)
        offline_df.sort_values(by='sequence',inplace=True)
        offline_df.drop_duplicates(subset=['sequence'],inplace=True)
        offline_df = offline_df.astype(object).fillna("")
        offline_dicts = offline_df.to_dict('records')
        pmag.magic_write(offline_meas_out, offline_dicts, 'measurements')
        measurements_df=meas_df # put all the non-offline treatments back into measurements_df
    if 'offline_treatment' in measurements_df.columns:
        measurements_df.drop(columns=['offline_treatment'],inplace=True)
    if 'offline_list' in measurements_df.columns:
        measurements_df.drop(columns=['offline_list'],inplace=True)
    measurements_df.sort_values(by='sequence',inplace=True)
    measurements_df.drop_duplicates(subset=['sequence'],inplace=True)
    measurements_df['treat_step_num']=measurements_df['sequence']
    measurements_df = measurements_df.astype(object).fillna("")
    measurements_df['description']=measurements_df['description']+':'+measurements_df['comment']
    measurements_df.drop(columns=['comment'],inplace=True)
    meas_dicts = measurements_df.to_dict('records')
    meas_dicts=pmag.measurements_methods3(meas_dicts,noave=noave)
    pmag.magic_write(meas_out, meas_dicts, 'measurements')

    return True, meas_out

### IODP_jr6_magic

def iodp_jr6_lore(jr6_file, dir_path=".", input_dir_path="",volume=None,noave=False,dc_field=50e-6,
                  meas_file="measurements.txt", spec_file="specimens.txt", specnum=0):
    """
    Convert IODP JR6 measurement files in MagIC file(s). This program
    assumes that you have created the specimens, samples, sites and location
    files using convert_2_magic.iodp_samples_csv from files downloaded from the LIMS online
    repository and that all samples are in that file.

    The specimen-coordinate directions are rotated into the IODP frame with
    the azimuth and dip of each row (0 and 90 for the usual placement, which
    is assumed where they are 0 and 0), so they match the geographic
    directions of the file. IRM steps get their field as treat_dc_field.

    Parameters
    ----------
    jr6_file : str
        input csv file downloaded from LIMS online repository
    dir_path : str
        output directory, default "."
    input_dir_path : str
        input file directory IF different from dir_path, default ""
    meas_file : str
        output measurement file name, default "measurements.txt"
    spec_file : str
        specimens file name created by, for example, convert_2_magic.iodp_samples_csv, default "specimens.txt"
        file should already be in dir_path
    volume : float
        volume in cm^3 by which the intensities are multiplied to get the moments. Default None: the
        "Sample volume" of the file or, where that is blank, the volume in the specimens table. A given
        volume is used even if the file has another one, with a warning
    noave : Boolean
         if False, average replicate measurements
    dc_field : float
        if ARM measurements are in the file, this was the DC bias field applied

    Returns
    --------
    type - Tuple : (True or False indicating if conversion was successful, meas_file name written)
    """
    # initialize defaults
    version_num = pmag.get_version()
    # format variables
    input_dir_path, output_dir_path = pmag.fix_directories(input_dir_path, dir_path)
    meas_reqd_columns=['specimen','measurement','experiment','sequence','quality','method_codes',\
                       'instrument_codes','citations',\
                       'treat_temp','treat_ac_field','treat_dc_field',\
                      'treat_dc_field_phi','treat_dc_field_theta','meas_temp',\
                      'dir_dec','dir_inc','magn_moment','magn_volume',\
                       'description','timestamp','software_packages',\
                       'external_database_ids','treat_step_num','meas_n_orient']
    jr6_file = pmag.resolve_file_name(jr6_file, input_dir_path)
    if not os.path.isfile(jr6_file):
        print('-W- input file not found:', jr6_file)
        return False, 'input file not found: ' + jr6_file
    spec_file = pmag.resolve_file_name(spec_file, dir_path)
    if not os.path.exists(spec_file):
        print('-W- specimens table not found:', spec_file)
        print('you must download and process the samples table from LORE before importing a JR6 file')
        print('see convert_2_magic.iodp_samples_csv for help')
        return False, "you must download and process the samples table from LORE before importing a JR6 file"
    specimens_df=pd.read_csv(spec_file,sep='\t',header=1)
    if len(specimens_df)==0:
        print ('you must download and process the samples table from LORE prior to using this')
        print ('see convert_2_magic.iodp_samples_csv for help')
        return False, ""
    LORE_specimens=list(specimens_df.specimen.unique())
    measurements_df=pd.DataFrame(columns=meas_reqd_columns)
    meas_out = os.path.join(output_dir_path, meas_file)
    citations = "This study"
    in_df=pd.read_csv(jr6_file)
    if len(in_df)==0:
        print ('you must download a csv file from the LIMS database and place it in your input_dir_path')
        return False, ""
    # (deg) or (\u00b0) in the labels; the treatment value is "Treatment value
    # (mT or \u00b0C or ex. B14)" in the 2019 LORE exports and "Treatment value (mT
    # or deg C or Agico code)" in the Zenodo releases (e.g. Exp. 402)
    in_df.columns=[iodp_header_label(col) for col in in_df.columns]
    value_keys=[col for col in in_df.columns if col.lower().startswith('treatment value')]
    value_key=value_keys[0] if value_keys else 'Treatment value'
    lore_columns=['Timestamp (UTC)','Treatment type',value_key,'Test No.',
                  'Declination (deg)','Inclination (deg)']
    missing=[col for col in lore_columns if col not in in_df.columns]
    if missing:
        print('-W- missing columns:', missing)
        return False, 'Could not find the LORE columns {} in {}'.format(missing, jr6_file)
    in_df.sort_values(by='Timestamp (UTC)',key=pd.to_datetime,kind='stable',inplace=True)
    in_df.sort_values(by=value_key,kind='stable',inplace=True)
    jr6_specimens=_iodp_specimens_in_table(in_df,specimens_df)
    for spec in list(jr6_specimens.unique()):
        if spec not in LORE_specimens:
            print (spec, ' not found in sample table')
    # set up defaults
    measurements_df['specimen']=jr6_specimens
    measurements_df['quality']='g'
    measurements_df['citations']='This study'
    measurements_df['meas_temp']=273
    measurements_df['software_packages']=version_num
    measurements_df["treat_temp"] = '%8.3e' % (273)  # room temp in kelvin
    measurements_df["meas_temp"] = '%8.3e' % (273)  # room temp in kelvin
    measurements_df["treat_ac_field"] = '0'
    measurements_df["treat_dc_field"] = '0'
    measurements_df["treat_dc_field_phi"] = '0'
    measurements_df["treat_dc_field_theta"] = '0'
    for col in ("treat_temp", "treat_dc_field"):
        measurements_df[col] = measurements_df[col].astype(object)
    measurements_df["treat_step_num"] = 1
    measurements_df['meas_n_orient'] = 3
    measurements_df["standard"] = 'u'  # assume all data are "good"
    measurements_df["dir_csd"] = '0'  # assume all data are "good"
    measurements_df["method_codes"] = 'LT-NO' # assume all are NRMs
    measurements_df['instrument_codes']="IODP-JR6" # assume all measurements on shipboard JR6
    measurements_df['timestamp']=pd.to_datetime(\
                               in_df['Timestamp (UTC)']).dt.strftime("%Y-%m-%dT%H:%M:%S")+'Z'
    # rotate the JR-6A (specimen) directions into the IODP frame with the
    # azimuth and dip entered at measurement, as REMA6 does for P1-P4 = 12 0 12 0
    # (the X axis has azimuth = azimuth and plunge = -dip); where they were not
    # entered (0 and 0), or the file has no such columns, assume the usual
    # placement, azimuth 0 and dip 90 (see iodp_jr6)
    incs=in_df['Inclination (deg)'].values
    decs=in_df['Declination (deg)'].values
    azimuth_key=[col for col in ['Azimuth','Azimuth (deg)'] if col in in_df.columns]
    dip_key=[col for col in ['Dip','Dip (deg)'] if col in in_df.columns]
    if azimuth_key and dip_key:
        azs=in_df[azimuth_key[0]].fillna(0).values.astype(float)
        dips=in_df[dip_key[0]].fillna(0).values.astype(float)
    else:
        azs,dips=np.zeros(len(decs)),np.zeros(len(decs))
    not_entered=(azs==0)&(dips==0)
    if not_entered.any() and azimuth_key and dip_key:
        print('-W- azimuth and dip are 0 (not entered) in {} rows of {}; the usual placement '
              '(azimuth 0, dip 90) is assumed for them. Hard-rock cubes measured in the IODP frame '
              '(orientation left blank on purpose) are then rotated wrongly'.format(
                  not_entered.sum(), os.path.basename(jr6_file)))
    dips[not_entered]=90.
    pls=-dips
    geo=np.vstack((decs,incs,azs,pls)).transpose()
    drot,irot=pmag.dogeo_V(geo)

    measurements_df['dir_dec']=drot # declination
    measurements_df['dir_inc']=irot # inclination
    try: measurements_df['magn_volume']=in_df['Intensity raw (A/m)'] # magnetization
    except KeyError as e: measurements_df['magn_volume']=in_df['Total intensity (A/m)'] # magnetization
    measurements_df['magn_moment']=measurements_df['magn_volume']*_iodp_cube_volume(
        in_df,jr6_specimens,specimens_df,volume,os.path.basename(jr6_file)) # moment in Am^2
    measurements_df['description']=in_df['Treatment type']
    measurements_df['treat_ac_field']=in_df[value_key]*1e-3 # initialize all treatments to AF in mT
    measurements_df.loc[measurements_df['description']=='AD',\
                        'method_codes']='LT-AF-Z'
    measurements_df.loc[measurements_df['description']=='AD',\
                        'instrument_codes']='IODP-JR6:IODP-D2000'
    measurements_df.loc[measurements_df['description']=='ARM',\
                        'method_codes']='LT-AF-I'
    measurements_df.loc[measurements_df['description']=='ARM',\
                        'instrument_codes']='IODP-JR6:IODP-D2000'
    measurements_df.loc[measurements_df['description']=='ARM',"treat_dc_field"] = dc_field #
    measurements_df['external_database_ids']='LORE['+in_df['Test No.'].astype('str')+']'
# add these later when controlled vocabs implemented
    measurements_df.loc[measurements_df['description']=='TD','method_codes']='LT-T-Z'
    measurements_df.loc[measurements_df['description']=='TD',\
                        'instrument_codes']='IODP-SRM:IODP-TDS'
    measurements_df.loc[measurements_df['description']=='TD',"treat_temp"] =\
                        in_df[value_key]+273
    measurements_df.loc[measurements_df['description']=='TD','treat_ac_field']=0
    # IRM steps: the value is the IRM field, not an AF field (an IRM "step" of
    # 0 mT is left as LT-NO with no field)
    irm=(measurements_df['description']=='IRM') & (in_df[value_key]!=0)
    measurements_df.loc[irm,'method_codes']='LT-IRM'
    measurements_df.loc[irm,'treat_ac_field']=0
    measurements_df.loc[irm,'treat_dc_field']=in_df.loc[irm,value_key]*1e-3

    measurements_df = measurements_df.astype(object).fillna("")
    meas_dicts = measurements_df.to_dict('records')
    meas_dicts=pmag.measurements_methods3(meas_dicts,noave=noave)
    pmag.magic_write(meas_out, meas_dicts, 'measurements')

    return True, meas_out


def iodp_kly4s_lore(kly4s_file, meas_out='measurements.txt',
                    spec_infile='specimens.txt', spec_out='specimens.txt',
                    instrument='IODP-KLY4S', actual_volume="",dir_path='.', input_dir_path=''):
    """
    Converts ascii files generated by SUFAR ver.4.0 and downloaded from the LIMS online
    repository to MagIC (datamodel 3) files

    Parameters
    ----------
    kly4s_file : str
        input LORE downloaded csv file, required
    meas_output : str
        measurement output filename, default "measurements.txt"
    spec_infile : str
        specimen infile, default specimens.txt
        [file created by iodp_samples_csv from LORE downloaded sample file]
    spec_outfile : str
        specimen outfile, default "kly4s_specimens.txt"
    instrument : str
        instrument name, default ""
    actual_volume : float
        the nominal volume is assumed to be 8cc or even 10cc, depending on the shipboard
        software used, actual_vol is the  actual specimen volume in cc
    dir_path : str
        output directory, default "."
    input_dir_path : str
        input file directory IF different from dir_path, default ""

    Returns
    --------
    type - Tuple : (True or False indicating if conversion was successful, file name written)

    """
    # initialize defaults
    version_num = pmag.get_version()
    # format variables
    input_dir_path, output_dir_path = pmag.fix_directories(input_dir_path, dir_path)
    # set up required columns
    meas_reqd_columns=['specimen','measurement','experiment','sequence','quality','method_codes',\
                       'instrument_codes','citations',\
                       'treat_temp','treat_ac_field','treat_dc_field',\
                      'treat_dc_field_phi','treat_dc_field_theta','meas_temp',\
                      'dir_dec','dir_inc','magn_moment','magn_volume',\
                       'description','timestamp','software_packages',\
                       'external_database_ids','treat_step_num']
    spec_reqd_columns=['specimen','sample','result_quality','method_codes','volume',\
                       'specimen_alternatives','citations',\
                      'aniso_type','aniso_s_n_measurements',\
                      'azimuth','dip','aniso_s_sigma',\
                      'aniso_s_unit','aniso_tilt_correction',]
    # sort out file paths
    kly4s_file = pmag.resolve_file_name(kly4s_file, input_dir_path)
    spec_out = pmag.resolve_file_name(spec_out, dir_path)
    spec_file=pmag.resolve_file_name(spec_infile, dir_path)
    meas_out = pmag.resolve_file_name(meas_out, dir_path)
    # read in necessary data:
    if not os.path.exists(spec_file):
        return False, "you must download and process the samples table from LORE before importing a KLY4S file"
    specs=pd.read_csv(spec_file,sep='\t',header=1) # read in existing specimen table
    if len(specs)==0:
        print ('you must download and process the samples table from LORE prior to using this')
        print ('see convert_2_magic.iodp_samples_csv for help')
        return False, ""
    LORE_specimens=list(specs.specimen.unique())
    in_df=pd.read_csv(kly4s_file)
    if len(in_df)==0:
        print ('you must download a csv file from the LIMS database and place it in your input_dir_path')
        return False, ""
    measurements_df=pd.DataFrame(columns=meas_reqd_columns)
    specimens_df=pd.DataFrame(columns=spec_reqd_columns)
    kly4s_specimens=_iodp_specimens_in_table(in_df,specs)
    for spec in list(kly4s_specimens.unique()):
        if spec not in LORE_specimens:
            print (spec, ' not found in specimen table')

    # set up defaults
        # specimens table defaults
    specimens_df['specimen']=kly4s_specimens
    specimens_df['sample']=kly4s_specimens
    specimens_df['result_quality']='g'
    specimens_df['citations']='This study'
    specimens_df['aniso_type']='AMS'
    specimens_df['aniso_s_n_measurements']=192
    specimens_df['aniso_tilt_correction']=0
    specimens_df['aniso_s_unit']='Normalized by trace'
    specimens_df['aniso_s_sigma']=''
    specimens_df['method_codes']= "LP-X:AE-H:LP-AN-MS"
    specimens_df['experiments']=specimens_df['specimen'].astype('str')+'_'+ "LP-AN-MS"
        # measurements table
    measurements_df['specimen']=kly4s_specimens
    measurements_df['quality']='g'
    measurements_df['citations']='This study'
    measurements_df['meas_temp']=273
    measurements_df['software_packages']=version_num
    measurements_df["treat_temp"] = '%8.3e' % (273)  # room temp in kelvin
    measurements_df["meas_temp"] = '%8.3e' % (273)  # room temp in kelvin
    measurements_df["treat_ac_field"] = '0'
    measurements_df["treat_dc_field"] = '0'
    measurements_df["treat_dc_field_phi"] = '0'
    measurements_df["treat_dc_field_theta"] = '0'
    measurements_df["treat_step_num"] = '1'
    measurements_df["standard"] = 'u'  # assume all data are "good"
    measurements_df['instrument_codes']="IODP-KLY4S" # assume all measurements on shipboard KLY4S
    measurements_df['description']='Bulk susceptibility measurement'
    measurements_df['method_codes']='LP-X'
    measurements_df['experiment']=measurements_df['specimen'].astype('str')+'_'+\
                                  measurements_df['method_codes'].astype('str')
    meas_num=range(len(kly4s_specimens))
    measurements_df['sequence']=meas_num
    measurements_df['measurement']=measurements_df['experiment'].astype('str')+'-'+\
                                   measurements_df['sequence'].astype('str')
# parse the measurement data into  columns
    nominal_volume=in_df['Sample volume (CC)']*1e-6 # convert cc to m^3
    if actual_volume:
        actual_volume=(1e-6*actual_volume)
        factor=nominal_volume/actual_volume
    else:
        actual_volume=nominal_volume
        factor=1
    measurements_df['susc_chi_volume']=in_df['Bulk susceptibility(SI)']*factor
    measurements_df['external_database_ids']='LORE['+in_df['Test No.'].astype('str')+']'
# parse specimen data into columns
    specimens_df['specimen_alternatives']=in_df['Text ID']
    specimens_df['volume']=actual_volume
    s1=in_df['Normalized tensor K11']
    s2=in_df['Normalized tensor K22']
    s3=in_df['Normalized tensor K33']
    s4=in_df['Normalized tensor K12']
    s5=in_df['Normalized tensor K23']
    s6=in_df['Normalized tensor K13']
    if 'Standard deviation(SI)' in in_df.columns:
        specimens_df['aniso_s_sigma']=in_df['Standard deviation(SI)']
    #if (s1+s2+s3)>.35: # AGICO format
    #    s1=s1/3
    #    s2=s2/3
    #    s3=s3/3
    #    s4=s4/3
    #    s5=s5/3
    #    s6=s6/3
    specimens_df['aniso_s'] = s1.astype('str')+':'+ s2.astype('str')+':'+s3.astype('str')+':'+\
                              s4.astype('str')+':'+ s5.astype('str')+':'+ s6.astype('str')
    tau1=in_df['Kmax susceptibility (SI)']/3
    v1_dec=in_df['Kmax dec (deg)']
    v1_inc=in_df['Kmax inc (deg)']
    specimens_df['aniso_v1']=tau1.astype('str')+":"+v1_dec.astype('str')+":"+v1_inc.astype('str')
    tau2=in_df['Kint susceptibility (SI)']/3
    v2_dec=in_df['Kint dec (deg)']
    v2_inc=in_df['Kint inc (deg)']
    specimens_df['aniso_v2']=tau2.astype('str')+":"+v2_dec.astype('str')+":"+v2_inc.astype('str')
    tau3=in_df['Kmin susceptibility (SI)']/3
    v3_dec=in_df['Kmin dec (deg)']
    v3_inc=in_df['Kmin inc (deg)']
    specimens_df['aniso_v3']=tau3.astype('str')+":"+v3_dec.astype('str')+":"+v3_inc.astype('str')
    # a tensor of negative bulk susceptibility is written with its sign (trace -1) and its axes in
    # algebraic order, one whose principal values have both signs in SI
    tensor_columns = ['Normalized tensor K11', 'Normalized tensor K22', 'Normalized tensor K33',
                      'Normalized tensor K12', 'Normalized tensor K23', 'Normalized tensor K13']
    for i in range(len(in_df)):
        sign, tensor, s_unit, sign_note = _ams_tensor_sign(in_df[tensor_columns].iloc[i],
                                                           measurements_df['susc_chi_volume'].iloc[i])
        if sign == 1:
            continue
        row = specimens_df.index[i]
        s_format = '{:.6e}' if s_unit == 'SI' else '{:.6f}'
        specimens_df.loc[row, 'aniso_s'] = ':'.join(s_format.format(v) for v in tensor)
        specimens_df.loc[row, 'aniso_s_unit'] = s_unit
        specimens_df.loc[row, 'description'] = sign_note
        tau, axes = pmag.doseigs(tensor)
        scale = abs(sum(tensor[:3]))
        for k in range(3):
            specimens_df.loc[row, 'aniso_v{}'.format(k + 1)] = ':'.join(
                [s_format.format(float(np.real(tau[k])) * scale), '{:.1f}'.format(axes[k][0]),
                 '{:.1f}'.format(axes[k][1])])
        print('-W- {}: {}'.format(specimens_df.loc[row, 'specimen'], sign_note))


# output data files
    measurements_df = measurements_df.astype(object).fillna("")
    meas_dicts = measurements_df.to_dict('records')

    pmag.magic_write(meas_out, meas_dicts, 'measurements')
    specimens_df = specimens_df.astype(object).fillna("")
    spec_dicts = specimens_df.to_dict('records')
    pmag.magic_write(spec_out, spec_dicts, 'specimens')

    return True, meas_out



def iodp_jr6(mag_file, dir_path=".", input_dir_path="",
             meas_file="measurements.txt", spec_file="specimens.txt",
             samp_file="samples.txt", site_file="sites.txt", loc_file="locations.txt",
             site="unknown", expedition="unknown", lat="", lon="",
             noave=False, volume=None, meth_code="LP-NO"):

    """
    Conversion for IODP jr6 format files into MagIC file(s)

    The .jr6 files of the shipboard JR-6A spinner magnetometer are written by
    AGICO's REMA6: each line has the specimen name (the sample Text ID,
    truncated to 9 characters), the treatment, the x, y, z components in the
    JR-6A frame, the exponent, the azimuth and dip entered at measurement and
    the orientation parameters P1-P4, which IODP sets to 12 0 12 0. Following
    the JR-6A User/Quick Start Guide of the JRSO, cubes are placed in the
    holder so that an azimuth of 0 and a dip of 90 rotate the JR-6A frame into
    the IODP frame (REMA6 prints the result as "geographic" coordinates, and
    LIMS stores it as the geographic declination and inclination). The
    directions are rotated with the azimuth and dip of each line (e.g. 180 and
    90 for samples in the archive-half frame), so they are written in the IODP
    core frame, and the samples get an azimuth and dip of 0, as in the other
    IODP converters. A line with azimuth 0 and dip 0 (not entered; e.g. the
    last step of UTESTA.jr6) is rotated as the usual placement, azimuth 0 and
    dip 90, and a warning lists those specimens: hard-rock cubes measured in
    the IODP frame with the orientation left blank (the guide's option 2)
    then need correcting. Files with other orientation parameters are
    refused; use jr6_jr6.

    Parameters
    ----------
    mag_file : str
        input file name
    dir_path : str
        working directory, default "."
    input_dir_path : str
        input file directory IF different from dir_path, default ""
    meas_file : str
        output measurement file name, default "measurements.txt"
    spec_file : str
        output specimen file name, default "specimens.txt"
    samp_file: str
        output sample file name, default "samples.txt"
    site_file : str
        output site file name, default "sites.txt"
    loc_file : str
        output location file name, default "locations.txt"
    site : str
        hole name (i.e., U1456A), default "unknown"
    expedition : str
        expedition name, (i.e. 312), default "unknown"
    lat : float
        latitude, default ""
    lon : float
        longitude, default ""
    noave : bool
       do not average duplicate measurements, default False (so by default, DO average)
    volume : float
        volume in ccs. A .jr6 file does not have it: the default None takes 12 (a one inch core one
        inch long) with a warning; IODP cubes are 7 or 8
    meth_code : str
        default "LP-NO"
        NB: additional codes "FS-C-DRILL-IODP:SP-SS-C:SO-V" will be added automatically

    Returns
    ---------
    Tuple : (True or False indicating if conversion was successful, meas_file name written)

    """

    def fix_separation(filename, new_filename):
        old_file = open(filename, 'r')
        new_file = open(new_filename, 'w')
        data = old_file.readlines()
        for line in data:
            ldata = line.split()
            if not ldata:
                continue
            if len(ldata[0]) > 10:
                ldata.insert(1, ldata[0][10:])
                ldata[0] = ldata[0][:10]
            ldata = [ldata[0]]+[d.replace('-', ' -') for d in ldata[1:]]
            new_line = ' '.join(ldata)+'\n'
            new_file.write(new_line)
        old_file.close()
        new_file.close()
        return new_filename

    # initialize some stuff
    demag = "N"
    version_num = pmag.get_version()
    input_dir_path, output_dir_path = pmag.fix_directories(input_dir_path, dir_path)
    if volume is None:
        volume = 12
        print('-W- no volume given: the moments are calculated with 12 cm3, the volume of a one inch core '
              'one inch long. IODP cubes are 7 or 8 cm3')
    # convert cc to m^3
    volume = float(volume) * 1e-6
    meth_code = meth_code+":FS-C-DRILL-IODP:SP-SS-C:SO-V"
    meth_code = meth_code.strip(":")
    if not mag_file:
        print("-W- You must provide an IODP_jr6 format file")
        return False, "You must provide an IODP_jr6 format file"

    mag_file = pmag.resolve_file_name(mag_file, input_dir_path)

    # validate variables
    if not os.path.isfile(mag_file):
        print('The input file you provided: {} does not exist.\nMake sure you have specified the correct filename AND correct input directory name.'.format(mag_file))
        return False, 'The input file you provided: {} does not exist.\nMake sure you have specified the correct filename AND correct input directory name.'.format(mag_file)

    # parse data
    temp = os.path.join(output_dir_path, 'temp.txt')
    fix_separation(mag_file, temp)
    infile = open(temp, 'r')
    lines = infile.readlines()
    infile.close()
    try:
        os.remove(temp)
    except OSError:
        print("problem with temp file")
    citations = "This study"
    MeasRecs, SpecRecs, SampRecs, SiteRecs, LocRecs = [], [], [], [], []
    unrotated = []  # specimens with lines without azimuth and dip
    for line in lines:
        MeasRec, SpecRec, SampRec, SiteRec, LocRec = {}, {}, {}, {}, {}
        line = line.split()
        spec_text_id = line[0]
        specimen = spec_text_id
        # columns: name, treatment, x, y, z, exponent, azimuth, dip, foliation
        # (2), lineation (2), P1, P2, P3, P4, precision
        if len(line) < 16:
            message = '{}: line of {} has {} columns, a .jr6 line has at least 16'.format(
                os.path.basename(mag_file), specimen, len(line))
            print(message)
            return False, message
        try:
            params = [float(p) for p in line[12:16]]
        except ValueError:
            params = []
        if params != [12, 0, 12, 0]:
            message = ('{}: {} has orientation parameters {}; iodp_jr6 reads the IODP setting '
                       '12 0 12 0, use jr6_jr6 for other files').format(
                           os.path.basename(mag_file), specimen, ' '.join(line[12:16]))
            print(message)
            return False, message
        # text IDs of current expeditions (e.g. E13016931, Exp. 402) have no
        # separator: the specimen is its own sample
        sample = specimen
        for dem in ['-', '_']:
            if dem in spec_text_id:
                sample = dem.join(spec_text_id.split(dem)[:-1])
                break
        location = expedition + site

        if specimen != "" and specimen not in [x['specimen'] if 'specimen' in list(x.keys()) else "" for x in SpecRecs]:
            SpecRec['specimen'] = specimen
            SpecRec['sample'] = sample
            SpecRec['volume'] = volume
            SpecRec['citations'] = citations
            SpecRecs.append(SpecRec)
        if sample != "" and sample not in [x['sample'] if 'sample' in list(x.keys()) else "" for x in SampRecs]:
            SampRec['sample'] = sample
            SampRec['site'] = site
            SampRec['citations'] = citations
            # the directions are written in the IODP core frame
            SampRec['azimuth'] = '0'
            SampRec['dip'] = '0'
            SampRec['bed_dip_direction'] = line[8]
            SampRec['bed_dip'] = line[9]
            SampRec['method_codes'] = meth_code
            SampRecs.append(SampRec)
        if site != "" and site not in [x['site'] if 'site' in list(x.keys()) else "" for x in SiteRecs]:
            SiteRec['site'] = site
            SiteRec['location'] = location
            SiteRec['citations'] = citations
            SiteRec['lat'] = lat
            SiteRec['lon'] = lon
            SiteRecs.append(SiteRec)
        if location != "" and location not in [x['location'] if 'location' in list(x.keys()) else "" for x in LocRecs]:
            LocRec['location'] = location
            LocRec['citations'] = citations
            LocRec['expedition_name'] = expedition
            LocRec['lat_n'] = lat
            LocRec['lon_e'] = lon
            LocRec['lat_s'] = lat
            LocRec['lon_w'] = lon
            LocRecs.append(LocRec)

        MeasRec['specimen'] = specimen
        MeasRec["citations"] = citations
        MeasRec['software_packages'] = version_num
        MeasRec["treat_temp"] = '%8.3e' % (273)  # room temp in kelvin
        MeasRec["meas_temp"] = '%8.3e' % (273)  # room temp in kelvin
        MeasRec["quality"] = 'g'
        MeasRec["standard"] = 'u'
        MeasRec["treat_step_num"] = '1'
        MeasRec["treat_ac_field"] = '0'

        # x, y, z in the JR-6A frame; with P1-P4 = 12 0 12 0, REMA6 rotates
        # them with the azimuth and dip entered into its "geographic" frame,
        # which for IODP placements is the core frame: in MagIC terms, the
        # X axis has azimuth = azimuth and plunge = -dip
        cart = np.array([float(line[2]), float(line[3]), float(line[4])])
        direction = pmag.cart2dir(cart)
        spec_azimuth, spec_dip = float(line[6]), float(line[7])
        if spec_azimuth == 0 and spec_dip == 0:
            # not entered: assume the usual placement (azimuth 0, dip 90)
            if specimen not in unrotated:
                unrotated.append(specimen)
            spec_dip = 90.
        core_dec, core_inc = pmag.dogeo(direction[0], direction[1], spec_azimuth, -spec_dip)
        expon = float(line[5])
        magn_volume = direction[2] * (10.0**expon)
        moment = magn_volume * volume

        MeasRec["magn_moment"] = str(moment)
        MeasRec["magn_volume"] = str(magn_volume)
        MeasRec["dir_dec"] = '%7.1f' % (core_dec % 360.)
        MeasRec["dir_inc"] = '%7.1f' % (core_inc)

        step = line[1]
        if step == 'NRM':
            meas_type = "LT-NO"
        elif step[0:2] == 'AD':
            meas_type = "LT-AF-Z"
            treat = float(step[2:])
            MeasRec["treat_ac_field"] = '%8.3e' % (
                treat*1e-3)  # convert from mT to tesla
        elif step[0:2] == 'TD':
            meas_type = "LT-T-Z"
            treat = float(step[2:])
            MeasRec["treat_temp"] = '%8.3e' % (treat+273.)  # temp in kelvin
        elif step[0:3] == 'ARM':
            meas_type = "LT-AF-I"
            treat = float(step[3:])
            MeasRec["treat_ac_field"] = '%8.3e' % (
                treat*1e-3)  # convert from mT to tesla
            MeasRec["treat_dc_field"] = '%8.3e' % (
                50e-6)  # assume 50uT DC field
            MeasRec["measurement_description"] = 'Assumed DC field - actual unknown'
        elif step[0] == 'A':
            meas_type = "LT-AF-Z"
            treat = float(step[1:])
            MeasRec["treat_ac_field"] = '%8.3e' % (
                treat*1e-3)  # convert from mT to tesla
        elif step[0] == 'T':
            meas_type = "LT-T-Z"
            treat = float(step[1:])
            MeasRec["treat_temp"] = '%8.3e' % (treat+273.)  # temp in kelvin
        elif step[0:3] == 'IRM':
            meas_type = "LT-IRM"
            treat = float(step[3:])
            MeasRec["treat_dc_field"] = '%8.3e' % (
                treat*1e-3)  # convert from mT to tesla
        else:
            message = 'unknown treatment type {} for specimen {}'.format(step, specimen)
            print(message)
            return False, message

        MeasRec['method_codes'] = meas_type
        MeasRecs.append(MeasRec.copy())

    if unrotated:
        print('-W- {}: azimuth and dip are 0 (not entered) in lines of {}; the usual placement '
              '(azimuth 0, dip 90) is assumed for them. Hard-rock cubes measured in the IODP '
              'frame (orientation left blank on purpose) need dip 0 instead'.format(
                  os.path.basename(mag_file), ', '.join(unrotated)))

    MeasOuts = pmag.measurements_methods3(MeasRecs, noave)
    _fill_required_codes(SpecRecs, SampRecs, MeasOuts, citations)
    con = cb.Contribution(output_dir_path, read_tables=[])

    con.add_magic_table_from_data(dtype='specimens', data=SpecRecs)
    con.add_magic_table_from_data(dtype='samples', data=SampRecs)
    con.add_magic_table_from_data(dtype='sites', data=SiteRecs)
    con.add_magic_table_from_data(dtype='locations', data=LocRecs)
    con.add_magic_table_from_data(dtype='measurements', data=MeasOuts)

    con.tables['specimens'].write_magic_file(custom_name=spec_file,dir_path=dir_path)
    con.tables['samples'].write_magic_file(custom_name=samp_file,dir_path=dir_path)
    con.tables['sites'].write_magic_file(custom_name=site_file,dir_path=dir_path)
    con.tables['locations'].write_magic_file(custom_name=loc_file,dir_path=dir_path)
    con.tables['measurements'].write_magic_file(custom_name=meas_file,dir_path=dir_path)

    return (True, meas_file)

### IODP_samples_magic conversion


def iodp_samples(samp_file, output_samp_file=None, output_dir_path='.',
                 input_dir_path='', data_model_num=3, spec_file="specimens.txt",
                 site_file="sites.txt", loc_file="locations.txt"):
    """
    Convert IODP samples data file into MagIC samples file.
    Default is to overwrite samples.txt in your working directory.
    With data model 3, the specimen volumes, the site depths and locations and
    the expedition go into specimens, sites and locations tables; records
    already in those tables are kept unless a new record has the same name.
    Samples are named by their interval; samples from the same interval have
    their Text ID added to the name.

    Parameters
    ----------
    samp_file : str
        path to IODP sample file to convert
    output_samp_file : str
        MagIC-format samples file to append to, default None
    output_dir_path : str
        output file directory, default "."
    input_dir_path : str
        input file directory IF different from output_dir_path, default ""
    data_model_num : int
        MagIC data model [2, 3], default 3
    spec_file : str
        output specimens file name (data model 3), default "specimens.txt"
    site_file : str
        output sites file name (data model 3), default "sites.txt"
    loc_file : str
        output locations file name (data model 3), default "locations.txt"

    Returns
    --------
    type - Tuple : (True or False indicating if conversion was successful, samp_file name written)

    """
    samp_file_name = "samples.txt"
    sample_alternatives = "sample_alternatives"
    method_codes = "method_codes"
    sample_name = "sample"
    site_name = "site"
    expedition_name = "expedition_name"
    location_name = "location"
    citation_name = "citations"
    dip = "dip"
    azimuth = "azimuth"
    core_depth = "core_depth"
    composite_depth = "composite_depth"
    timestamp = "timestamp"
    file_type = "samples"
    data_model_num = int(float(data_model_num))
    if data_model_num == 2:
        samp_file_name = "er_samples.txt"
        sample_alternatives = "er_sample_alternatives"
        method_codes = "magic_method_codes"
        sample_name = "er_sample_name"
        site_name = "er_site_name"
        expedition_name = "er_expedition_name"
        location_name = "er_location_name"
        citation_name = "er_citation_names"
        dip = "sample_dip"
        azimuth = "sample_azimuth"
        core_depth = "sample_core_depth"
        composite_depth = "sample_composite_depth"
        timestamp = "sample_date"
        file_type = "er_samples"


    text_key = None
    comp_depth_key = ""
    input_dir_path, output_dir_path = pmag.fix_directories(input_dir_path, output_dir_path)
    samp_file = pmag.resolve_file_name(samp_file, input_dir_path)
    Samps = []
    samp_out = os.path.join(output_dir_path, samp_file_name)
    if output_samp_file:
        samp_out = os.path.join(output_dir_path, output_samp_file)
        if os.path.exists(samp_out):
            Samps, file_type = pmag.magic_read(samp_out)
            print(len(Samps), ' read in from: ', samp_out)
    fin = open(samp_file, "r")
    file_input = fin.readlines()
    fin.close()
    keys = file_input[0].replace('\n', '').split(',')
    keys = [key.strip('"').strip("'") for key in keys]
    comp_depth_key, warnings = iodp_composite_depth_key(keys)
    for warning in warnings:
        print('-W-', warning)
    # in an export with a Depth Method column, Top Depth (m) is in the depth
    # scale that column names for each sample
    method_key = "Depth Method" if "Depth Method" in keys else ""
    # incorporate changes to LIMS data model, while maintaining backward
    # compatibility
    if "Top Depth (m)" in keys:
        depth_key = "Top Depth (m)"
    elif "CSF-A Top (m)" in keys:
        depth_key = "CSF-A Top (m)"
    elif "Top depth CSF-A (m)" in keys:
        depth_key = "Top depth CSF-A (m)"
    if "Text Id" in keys:
        text_key = "Text Id"
    elif "Text identifier" in keys:
        text_key = "Text identifier"
    elif "Text ID" in keys:
        text_key = "Text ID"
    date_key = ""
    if "Sample Date Logged" in keys:
        date_key = "Sample Date Logged"
    elif "Sample date logged" in keys:
        date_key = "Sample date logged"
    elif "Date sample logged" in keys:
        date_key = "Date sample logged"
    elif "Timestamp (UTC)" in keys:
        date_key = "Timestamp (UTC)"
    if 'Volume (cc)' in keys:
        volume_key = 'Volume (cc)'
    if 'Volume (cm^3)' in keys:
        volume_key = 'Volume (cm^3)'
    if 'Volume (cm3)' in keys:
        volume_key = 'Volume (cm3)'
    if not text_key:
        return False, "Could not extract the necessary data from your input file.\nPlease make sure you are providing a correctly formatted IODP samples csv file."
    ErSamples, samples, file_format = [], [], 'old'
    SpecRecs, SiteRecs, LocRecs = [], [], []
    for line in file_input[1:]:
        if line[0] != '0':
            ODPRec, SampRec = {}, {}
            interval, core = "", ""
            rec = line.replace('\n', '').split(',')
            if len(rec) < 2:
                print("Error in csv file, blank columns")
                break
            for k in range(len(keys)):
                ODPRec[keys[k]] = rec[k].strip('"')
            SampRec[sample_alternatives] = ODPRec[text_key]
            if "Label Id" in keys:  # old format
                label = ODPRec['Label Id'].split()
                if len(label) > 1:
                    interval = label[1].split('/')[0]
                    pieces = label[0].split('-')
                    core = pieces[2]
                while len(core) < 4:
                    core = '0' + core  # my way
            else:  # new format
                file_format = 'new'
                pieces = [ODPRec['Exp'], ODPRec['Site'] + ODPRec['Hole'],
                          ODPRec['Core'] + ODPRec['Type'], ODPRec['Sect'], ODPRec['A/W']]
                interval = ODPRec['Top offset (cm)'].split(
                    '.')[0].strip()  # only integers allowed!
                core = ODPRec['Core'] + ODPRec['Type']
            if core != "" and interval != "":
                SampRec[method_codes] = 'FS-C-DRILL-IODP:SP-SS-C:SO-V'
                if file_format == 'old':
                    SampRec[sample_name] = pieces[0] + '-' + pieces[1] + \
                        '-' + core + '-' + pieces[3] + \
                        '-' + pieces[4] + '-' + interval
                else:
                    SampRec[sample_name] = pieces[0] + '-' + pieces[1] + '-' + core + '-' + \
                        pieces[3] + '_' + pieces[4] + '_' + \
                        interval  # change in sample name convention
                SampRec[site_name] = SampRec[sample_name]
                # pieces=SampRec['er_sample_name'].split('-')
                SampRec[expedition_name] = pieces[0]
                SampRec[location_name] = pieces[1]
                SampRec[citation_name] = "This study"
                SampRec[dip] = "0"
                SampRec[azimuth] = "0"
                if method_key and 'CCSF' in ODPRec[method_key].upper():
                    SampRec[core_depth] = ""
                    SampRec[composite_depth] = ODPRec[depth_key]
                else:
                    SampRec[core_depth] = ODPRec[depth_key]
                if ODPRec[volume_key] != "":
                    SampRec['sample_volume'] = str(
                        float(ODPRec[volume_key]) * 1e-6)
                else:
                    SampRec['sample_volume'] = '1'
                if comp_depth_key != "" and ODPRec[comp_depth_key] != "":
                    SampRec[composite_depth] = ODPRec[comp_depth_key]
                date = ""
                if date_key:
                    date = iodp_sample_date(ODPRec[date_key], utc=(date_key == "Timestamp (UTC)"),
                                            data_model_num=data_model_num)
                SampRec[timestamp] = date
                if data_model_num == 3:
                    # MagIC 3 keeps these in the specimens, sites and locations tables
                    volume = SampRec.pop('sample_volume')
                    if ODPRec[volume_key] == "":
                        volume = ""  # unknown
                    # the specimen is the sample (method codes as in iodp_samples_csv)
                    SpecRecs.append({'specimen': SampRec[sample_name],
                                     'sample': SampRec[sample_name],
                                     'volume': volume, 'citations': "This study",
                                     'method_codes': SampRec[method_codes]})
                    SiteRec = {'site': SampRec[site_name],
                               'location': SampRec.pop(location_name),
                               'core_depth': SampRec.pop(core_depth),
                               'citations': "This study"}
                    if composite_depth in SampRec:
                        SiteRec['composite_depth'] = SampRec.pop(composite_depth)
                    SiteRecs.append(SiteRec)
                    expedition = SampRec.pop(expedition_name)
                    if SiteRec['location'] not in [rec['location'] for rec in LocRecs]:
                        LocRecs.append({'location': SiteRec['location'],
                                        'expedition_name': expedition,
                                        'citations': "This study"})
                ErSamples.append(SampRec)
                samples.append(SampRec[sample_name])
    interval_names = samples
    samples = list(_iodp_distinct_names(pd.Series(interval_names, dtype=object), pd.Series(
        [rec[sample_alternatives] for rec in ErSamples], dtype=object)))
    for k, name in enumerate(samples):
        ErSamples[k][sample_name] = ErSamples[k][site_name] = name
        if data_model_num == 3:
            SpecRecs[k]['specimen'] = SpecRecs[k]['sample'] = SiteRecs[k]['site'] = name
    if len(Samps) > 0:
        for samp in Samps:
            if samp[sample_name] not in samples + interval_names:
                ErSamples.append(samp)
    Recs, keys = pmag.fillkeys(ErSamples)
    pmag.magic_write(samp_out, Recs, file_type)
    print('sample information written to: ', samp_out)
    if data_model_num == 3:
        for recs, fname, dtype in [(SpecRecs, spec_file, 'specimens'),
                                   (SiteRecs, site_file, 'sites'),
                                   (LocRecs, loc_file, 'locations')]:
            out = os.path.join(output_dir_path, fname)
            name = dtype[:-1]
            if os.path.exists(out):  # keep the records of other names
                new_names = [rec[name] for rec in recs] + interval_names
                old_recs, _ = pmag.magic_read(out)
                recs = recs + [rec for rec in old_recs if rec.get(name) not in new_names]
            recs, _ = pmag.fillkeys(recs)
            pmag.magic_write(out, recs, dtype)
    return True, samp_out


def iodp_sample_date(value, utc=False, data_model_num=3):
    """
    Convert the date of a LIMS sample export to a MagIC timestamp.

    LIMS sample exports give the date the sample was logged as M/D/YY H:MM
    (e.g. 6/18/10 14:02, Exp. 318) or YYYY-MM-DD HH:MM:SS (LORE, 2019). Only
    the "Timestamp (UTC)" column states its time zone; the "Date sample
    logged" columns do not, so their timestamps are written without one.

    Args:
        value (str): the date as given in the file
        utc (bool): the column is in UTC, default False
        data_model_num (int): MagIC data model, 3 (ISO 8601) or 2
            (yyyy:mm:dd:hh:mm:ss.00), default 3

    Returns:
        str: the timestamp, or "" if the value is blank or not a date
    """
    value = value.strip().strip('"')
    if not value:
        return ""
    for fmt in ['%m/%d/%y %H:%M', '%m/%d/%Y %H:%M', '%m/%d/%y %H:%M:%S', '%m/%d/%Y %H:%M:%S',
                '%Y-%m-%d %H:%M:%S', '%Y-%m-%d %H:%M', '%Y-%m-%dT%H:%M:%S']:
        try:
            date = datetime.datetime.strptime(value, fmt)
            break
        except ValueError:
            continue
    else:
        print('-W- could not read the date {}; the timestamp is left blank'.format(value))
        return ""
    if int(data_model_num) == 2:
        return date.strftime('%Y:%m:%d:%H:%M:%S.00')
    return date.strftime('%Y-%m-%dT%H:%M:%S') + ('Z' if utc else '')


def iodp_sample_names(df):
    """
    Convert expedition, hole, section, type, interval to sample name in format:
    exp-hole-type-sect-interval

    Parameters
    ___________
    df : Pandas DataFrame
         dataframe read in from .csv file downloaded from LIMS online database

    Returns
    --------------

    holes : list
           IODP Holes name in format U999A

    specimens : pandas Series
            series with sample names, e.g. 999-U999A-1H-1-W-1
            (cubes from the same interval have the same name here, see
            _iodp_distinct_names)


    """
    if 'Top offset (cm)' in df.columns:
        offset_key='Top offset (cm)'
    elif 'Offset (cm)' in df.columns:
        offset_key='Offset (cm)'
    else:
        print ('No offset key found')
        return False,[]
    interval=df[offset_key].astype('float').astype('str')
    holes=df['Site'].astype('str')+df['Hole']
    specimens=df['Exp'].astype('str')+'-'+holes +'-'+df['Core'].astype('str')+df['Type'].astype('str')+\
              '-'+df['Sect'].astype('str')+ '-' + df['A/W']+'-'+ interval
    return holes, specimens


def _iodp_distinct_names(specimens, text_ids):
    """
    Tell apart the cubes that were taken from the same interval.

    Names made from the interval are the same for such cubes; the LIMS Text ID
    (e.g. CUBE9805311) is unique. It is added to the name of every cube that
    shares its interval with another one (999-U999A-1H-1-W-26.0-CUBE9805311);
    all other names stay as they are.

    Args:
        specimens (pandas.Series): names made from the interval
        text_ids (pandas.Series): the Text ID of each row, with the same index

    Returns:
        pandas.Series: the names
    """
    text_ids = text_ids.astype(object).where(text_ids.notna(), '').astype(str).str.strip()
    text_ids = text_ids.where(text_ids != '')
    shared = text_ids.groupby(specimens).transform('nunique') > 1
    return specimens.where(~shared | text_ids.isna(), specimens + '-' + text_ids)


def _iodp_specimens_in_table(df, specimens_df):
    """
    The specimen names of a LORE measurement file, as in the specimens table.

    iodp_samples_csv writes the LIMS Text ID of each specimen to
    specimen_alternatives. The measurement files have it too, so each row gets
    the name of the specimen with its Text ID. A row whose Text ID is not in the
    table gets the name of its interval, with the Text ID added if that is the
    name of another cube in the file or in the table.

    Args:
        df (pandas.DataFrame): the measurement file
        specimens_df (pandas.DataFrame): the specimens table

    Returns:
        pandas.Series: the specimen names
    """
    _, specimens = iodp_sample_names(df)
    if 'Text ID' not in df.columns:
        return specimens
    text_ids = df['Text ID'].astype(str).str.strip()
    specimen_of, named_otherwise = {}, set()
    # tables written by PmagPy 4.6 and earlier have specimen_name_alternatives
    for column in ('specimen_alternatives', 'specimen_name_alternatives'):
        if column not in specimens_df.columns:
            continue
        table = specimens_df.dropna(subset=[column])
        for specimen, alternatives in zip(table['specimen'], table[column]):
            named_otherwise.add(specimen)
            for alternative in str(alternatives).split(':'):
                specimen_of.setdefault(alternative.strip(), specimen)
    in_table = text_ids.map(specimen_of)
    cubes_of = text_ids[in_table.notna()].groupby(in_table).unique()
    for specimen, cubes in cubes_of[cubes_of.map(len) > 1].items():
        print('-W- the specimens table has one name, {}, for the cubes {}, so their measurements are merged; '
              'make the table again with iodp_samples_csv to tell them apart'.format(specimen, ', '.join(cubes)))
    names = _iodp_distinct_names(specimens, df['Text ID'])
    other_cube = specimens.isin(named_otherwise) & df['Text ID'].notna()
    names = names.where(~other_cube, specimens + '-' + text_ids)
    for interval, text_id, specimen in sorted(set(zip(specimens, text_ids, in_table.fillna('')))):
        if specimen not in ('', interval, interval + '-' + text_id):
            print('-W- {} is at {} in the measurement file but is {} in the specimens table, '
                  'which is the name used'.format(text_id, interval, specimen))
    return in_table.where(in_table.notna(), names)


def _iodp_lims_volume(df, specimens):
    """
    The volumes with which LIMS calculated the intensities of a file.

    An IODP SRM file has the raw moment (x, y, z) and the raw intensity of each
    measurement, so their ratio is the volume used: 7.00 or 8.00 cm^3 for the
    cubes of the example files. For section halves it is not the volume of a
    piece of core but that sensed by the pickup coils, 15.59 cm^2 times the
    response length of each axis (about 6.07, 6.21 and 9.92 cm for x, y and z),
    so it lies between 95 and 155 cm^3 and depends on the direction of the
    moment. A specimen gets the median of its measurements, so that its moments
    stay proportional to its magnetizations.

    Args:
        df (pandas.DataFrame): the file, a row per measurement
        specimens (pandas.Series): the specimen name of each row, with the same index

    Returns:
        pandas.Series: the volume in m^3 for each row. Without moments and
            raw intensities it is that of the "Sample volume" column, or NaN
    """
    moment_cols = [col for col in df.columns if col.startswith('Magnetic moment ')]
    intensity_cols = [col for col in df.columns if col.startswith('Intensity raw')]
    volume_cols = [col for col in df.columns if col.startswith('Sample volume')]
    volume = pd.Series(np.nan, index=df.index)
    if len(moment_cols) == 3 and intensity_cols:
        raw_moment = np.sqrt((df[moment_cols].apply(pd.to_numeric, errors='coerce')**2).sum(
            axis=1, skipna=False))
        raw_intensity = pd.to_numeric(df[intensity_cols[0]], errors='coerce')
        measured = (raw_moment > 0) & (raw_intensity > 0) & np.isfinite(raw_intensity)
        volume = (raw_moment / raw_intensity.where(measured)).groupby(specimens).transform('median')
    if volume_cols:
        volume = volume.fillna(pd.to_numeric(df[volume_cols[0]], errors='coerce') * 1e-6)
    return volume


def _iodp_cube_volume(df, specimens, specimens_df, volume, file_name):
    """
    The volume that turns the intensity of each row of a LORE file into a moment.

    That is the given volume; else the volume LIMS used (_iodp_lims_volume);
    else that of the specimen in the specimens table. A warning is printed where
    a given volume is not the one LIMS used, and where the volume is unknown.

    Args:
        df (pandas.DataFrame): the file, a row per measurement
        specimens (pandas.Series): the specimen name of each row
        specimens_df (pandas.DataFrame): the specimens table
        volume (float): volume in cm^3, or None (or "") if not given
        file_name (str): for the warnings

    Returns:
        pandas.Series: the volume in m^3 for each row, NaN if unknown
    """
    lims_volume = _iodp_lims_volume(df, specimens)
    if volume not in (None, ''):
        volume = float(volume) * 1e-6
        other = lims_volume[abs(lims_volume / volume - 1) > 0.01]
        if len(other) > 0:
            print('-W- {}: the moments are the intensities times the given volume, {:.2f} cm3, but LIMS '
                  'used {} cm3 for {} of {} rows'.format(
                      file_name, volume * 1e6, ', '.join(sorted(set('{:.2f}'.format(v * 1e6) for v in other))),
                      len(other), len(df)))
        return pd.Series(volume, index=df.index)
    if 'volume' in specimens_df.columns:
        table = specimens_df.drop_duplicates('specimen').set_index('specimen')['volume']
        lims_volume = lims_volume.fillna(specimens.map(pd.to_numeric(table, errors='coerce')))
    unknown = specimens[lims_volume.isna()]
    if len(unknown) > 0:
        print('-W- {}: no volume for {}; the moments are left blank unless you give a volume'.format(
            file_name, ', '.join(unknown.astype(str).unique())))
    return lims_volume


def iodp_samples_csv(lims_sample_file, spec_file='specimens.txt',samp_file="samples.txt",
                     site_file="sites.txt",loc_file="locations.txt",dir_path='.',
                     input_dir_path='',comp_depth_key="",lat="",lon="",
                     exp_name="",exp_desc="",age_low="",age_high=""):
    """
    Convert IODP samples data file downloaded from LIMS as .csv file into datamodel 3.0 MagIC samples file.
    Default is to overwrite samples.txt in your working directory.

    Specimens, samples and sites are named by their interval, e.g.
    999-U999A-1H-1-W-10.0. Cubes from the same interval have their Text ID added,
    e.g. 999-U999A-1H-1-W-26.0-CUBE9805311. The Text ID of every specimen is in
    specimen_alternatives, by which iodp_dscr_lore, iodp_jr6_lore and
    iodp_kly4s_lore find the specimen of each measurement.

    Parameters
    ----------
    lims_sample_file : str
        path to IODP sample file to convert
    dir_path : str
        working directory, default "."
    input_dir_path : str
        input file directory IF different from dir_path, default ""

    spec_file : str
        output specimens.txt file name
    samp_file : str
        output samples.txt file name
    site_file : str
        output sites.txt file name
    loc_file : str
        output locations.txt name
    comp_depth_key : str
        column of the composite depth (CCSF), default "": the CCSF column of
        the file, if it has one (see iodp_composite_depth_key). core_depth is
        CSF-A, and CSF-A or CSF-B is never written to composite_depth.
    lat : float
        latitude of hole location
    lon : float
        longitude of hole location
    exp_name : str
        expedition number (e.g., 382)
    exp_description :str
        expedition nick name (e.g., Iceberg Alley)
    age_high : float
        maximum age of hole in Ma, default "" (no ages are written)
    age_low : float
        minimum age of hole in Ma, default ""

    NOTE:  all output files will overwrite existing files.

    Returns
    --------
    type - Tuple : (True or False indicating if conversion was successful,file names written)

    """
    # define required columns for samples, sites, locations (holes).
    spec_reqd_columns=['specimen','sample','result_quality','method_codes','volume',\
                       'specimen_alternatives','citations']
    samp_reqd_columns=['sample','site','result_type','result_quality',\
                       'azimuth','dip','azimuth_dec_correction','method_codes','citations']
    site_reqd_columns=['site','location','lat','lon','result_type','result_quality','method_codes',\
                       'core_depth','composite_depth',\
                       'geologic_types','geologic_classes','lithologies',\
                      'age','age_low','age_high','age_unit','citations']
    loc_reqd_columns=['location', 'expedition_name','expedition_ship','expedition_description','lat_s','lat_n',\
                      'geologic_classes','lithologies','location_type',\
                      'lon_w','lon_e','age_low','age_high','age_unit','citations']
    # fix the path names for input and output directories (if different)
    input_dir_path, output_dir_path = pmag.fix_directories(input_dir_path, dir_path)
    # find the input sample file name downloaded from LORE
    samp_file_name = pmag.resolve_file_name(lims_sample_file, input_dir_path)
    if not os.path.isfile(samp_file_name):
        print('-W- input file not found:', samp_file_name)
        return False, 'input file not found: ' + samp_file_name
    # set the output file names
    spec_out = os.path.join(output_dir_path, spec_file)
    samp_out = os.path.join(output_dir_path, samp_file)
    site_out = os.path.join(output_dir_path, site_file)
    loc_out = os.path.join(output_dir_path, loc_file)
    # read in the data from the downloaded .csv file
    iodp_sample_data=pd.read_csv(samp_file_name)
    name_columns=['Hole','Type','Sect','Top offset (cm)','Top depth CSF-A (m)','A/W']
    missing=[col for col in name_columns if col not in iodp_sample_data.columns]
    if missing:
        return False, "Could not find the columns {} in your input file.\nFor older LIMS sample files use convert_2_magic.iodp_samples".format(missing)
    # get rid of incomplete sample rows
    iodp_sample_data.dropna(subset=name_columns,
                            inplace=True)

    # replace the 'nan' values with blanks
    iodp_sample_data = iodp_sample_data.astype(object).fillna("")
    # check if there are data
    if len(iodp_sample_data)==0:
        return False, "Could not extract the necessary data from your input file.\nPlease make sure you are providing a correctly formatted IODP samples csv file."
    # create the MagIC data model 3.0 DataFrames with the required column
    specimens_df=pd.DataFrame(columns = spec_reqd_columns)
    samples_df=pd.DataFrame(columns = samp_reqd_columns)
    sites_df=pd.DataFrame(columns = site_reqd_columns)
    # set some column headers for the sample master .csv file
    depth_key = "Top depth CSF-A (m)"
    text_key = "Text ID"
    if text_key not in iodp_sample_data.columns:
        text_key = "Text identifier" # LIMS exports of about 2015
    date_key = "Date sample logged"
    volume_key = 'Volume (cm3)'
    if volume_key not in iodp_sample_data.columns:
        volume_key = 'Sample volume (CC)'
    if volume_key not in iodp_sample_data.columns:
        volume_key = 'Sample volume (cm3)'
    if volume_key not in iodp_sample_data.columns:
        volume_key = 'Volume (cc)' # LIMS exports of about 2015
    # convert the meta data in the sample master to MagIC datamodel 3
    # construct the sample name
    holes,interval_names=iodp_sample_names(iodp_sample_data)
    specimens=_iodp_distinct_names(interval_names,iodp_sample_data[text_key])
    # put the sample name in the specimen, sample, site
    specimens_df['specimen']=specimens
    specimens_df['sample']=specimens
    samples_df['sample']=specimens
    samples_df['site']=specimens

    # add required meta-data for each hole to the locations table
    unique_holes=list(holes.unique())
    loc_dicts=[]
    for hole in unique_holes:
        loc_dict={}
        print (hole)
        loc_dict['location']=hole
        loc_dict['expedition_name']=exp_name
        loc_dict['expedition_ship']='JOIDES Resolution'
        loc_dict['expedition_description']=exp_desc
        loc_dict['lat_s']=lat
        loc_dict['lat_n']=lat
        loc_dict['lon_w']=lon
        loc_dict['lon_e']=lon
        loc_dict['location_type']="Drill Site"
        loc_dict['citations']='This study'
        loc_dict['age_high']=age_high
        loc_dict['age_low']=age_low
        loc_dict['age_unit']='Ma' if str(age_low)+str(age_high) else ""

        loc_dicts.append(loc_dict)
    # add in the rest to the sites table
    sites_df['site']=specimens
    sites_df['core_depth']=iodp_sample_data['Top depth CSF-A (m)']
    sites_df['lat']=lat
    sites_df['lon']=lon
    sites_df['result_type']='i'
    sites_df['result_quality']='g'
    sites_df['method_codes']='FS-C-DRILL-IODP'
    sites_df['location']=holes
    sites_df['citations']="This study"
    comp_depth_key, warnings = iodp_composite_depth_key(iodp_sample_data.columns, comp_depth_key)
    for warning in warnings:
        print('-W-', warning)
    if comp_depth_key: sites_df['composite_depth']=iodp_sample_data[comp_depth_key]
    # now do the samples

    samples_df['method_codes']='FS-C-DRILL-IODP:SP-SS-C:SO-V' # could put in sampling tool...
    samples_df['site']=specimens # same as sample and specimen name
    samples_df['result_type']='i'
    samples_df['result_quality']='g'
    samples_df['azimuth']='0'
    samples_df['dip']='0'
    samples_df['citations']='This study'

    # NEED TO ADD TIMESTAMP FROM TIMESTAMP KEY SOMEDAY
    # and the specimens
    specimens_df['specimen_alternatives']=iodp_sample_data[text_key]
    specimens_df['result_quality']='g'
    specimens_df['method_codes']='FS-C-DRILL-IODP:SP-SS-C:SO-V'
    specimens_df['volume']=pd.to_numeric(iodp_sample_data[volume_key],errors='coerce')*1e-6 # convert from cm^3 to m^3
    specimens_df['citations']='This study'
    # fill in the np.nan with blanks
    specimens_df = specimens_df.astype(object).fillna("")
    # make specimen_df format compatible with MagicDataFrame
    specimens_df.index = specimens_df['specimen']
    specimens_df.index.name = 'specimen name'
    # combine with old specimen records if available
    if os.path.exists(spec_out):
        old_specimens = cb.MagicDataFrame(spec_out)
        # a name that several cubes shared is replaced by the names of these cubes
        shared_names = set(interval_names) - set(specimens)
        old_specimens.df = old_specimens.df[~old_specimens.df['specimen'].isin(shared_names)]
        old_specimens.df = old_specimens.merge_dfs(specimens_df)
        old_specimens.write_magic_file(spec_out)
    else:
        spec_dicts = specimens_df.to_dict('records')
        pmag.magic_write(spec_out, spec_dicts, 'specimens')

    # fill in the np.nan with blanks
    samples_df = samples_df.astype(object).fillna("")
    sites_df = sites_df.astype(object).fillna("")
    # save the files in the designated spots samp_out, site_out and loc_out
    samp_dicts = samples_df.to_dict('records')
    pmag.magic_write(samp_out, samp_dicts, 'samples')
    site_dicts = sites_df.to_dict('records')
    pmag.magic_write(site_out, site_dicts, 'sites')
    pmag.magic_write(loc_out, loc_dicts, 'locations')
    return True, samp_out


def iodp_samples_srm(df, spec_file='specimens.txt',samp_file="samples.txt",site_file="sites.txt",dir_path='.',
                 input_dir_path='',comp_depth_key="",lat="",lon=""):
    """
    Convert IODP samples data generated from the SRM measurements file into datamodel 3.0 MagIC samples file.
    Default is to overwrite the output files in your working directory.

    Parameters
    ----------
    df : str
        Pandas DataFrame of SRM Archive data
    dir_path : str
        working directory, default "."
    input_dir_path : str
        input file directory IF different from dir_path, default ""

    spec_file : str
        output specimens.txt file name
    samp_file : str
        output samples.txt file name
    site_file : str
        output sites.txt file name
    comp_depth_key : str
        column of the composite depth (CCSF), default "": the CCSF column of
        the file, if it has one (see iodp_composite_depth_key). core_depth is
        CSF-A, and CSF-A or CSF-B is never written to composite_depth.
    lat : float
        latitude of hole location
    lon : float
        longitude of hole location

    NOTE:  all output files will overwrite existing files.

    Returns
    --------
    type - Tuple : (True or False indicating if conversion was successful,file names written)

    """
    # define required columns for samples, sites, locations (holes).
    spec_reqd_columns=['specimen','sample','result_quality','method_codes','volume',\
                       'specimen_alternatives','citations']
    samp_reqd_columns=['sample','site','result_type','result_quality',\
                       'azimuth','dip','azimuth_dec_correction','method_codes','citations']
    site_reqd_columns=['site','location','lat','lon','result_type','result_quality','method_codes',\
                       'core_depth','composite_depth',\
                       'geologic_types','geologic_classes','lithologies',\
                      'age','age_low','age_high','age_unit','citations']
    # fix the path names for input and output directories (if different)
    input_dir_path, output_dir_path = pmag.fix_directories(input_dir_path, dir_path)
    # find the input sample file name downloaded from LORE
    # set the output file names
    spec_out = os.path.join(output_dir_path, spec_file)
    samp_out = os.path.join(output_dir_path, samp_file)
    site_out = os.path.join(output_dir_path, site_file)
    # read in the data from the downloaded .csv file
    # create the MagIC data model 3.0 DataFrames with the required column
    specimens_df=pd.DataFrame(columns = spec_reqd_columns)
    samples_df=pd.DataFrame(columns = samp_reqd_columns)
    sites_df=pd.DataFrame(columns = site_reqd_columns)
    # set some column headers for the sample master .csv file
    depth_key = "Depth CSF-A (m)"
    text_key = "Text ID"
    date_key = "Date sample logged"
    volume_key = 'Volume (cm3)'
    # convert the meta data in the sample master to MagIC datamodel 3
    # construct the sample name

    holes,specimens=iodp_sample_names(df)
    # put the sample name in the specimen, sample, site
    specimens_df['specimen']=specimens
    specimens_df['sample']=specimens
    samples_df['sample']=specimens
    samples_df['site']=specimens

    # add in the rest to the sites table
    sites_df['site']=specimens
    sites_df['core_depth']=df[depth_key]
    sites_df['lat']=lat
    sites_df['lon']=lon
    sites_df['result_type']='i'
    sites_df['result_quality']='g'
    sites_df['method_codes']='FS-C-DRILL-IODP'
    sites_df['location']=holes[0]
    sites_df['citations']="This study"
    comp_depth_key, warnings = iodp_composite_depth_key(df.columns, comp_depth_key)
    for warning in warnings:
        print('-W-', warning)
    if comp_depth_key:
        sites_df['composite_depth']=df[comp_depth_key]
    # now do the samples

    samples_df['method_codes']='FS-C-DRILL-IODP:SP-SS-C:SO-V' # could put in sampling tool...
    samples_df['site']=specimens # same as sample and specimen name
    samples_df['result_type']='i'
    samples_df['result_quality']='g'
    samples_df['azimuth']='0'
    samples_df['dip']='0'
    samples_df['citations']='This study'

    # NEED TO ADD TIMESTAMP FROM TIMESTAMP KEY SOMEDAY
    # and the specimens
    specimens_df['result_quality']='g'
    specimens_df['method_codes']='FS-C-DRILL-IODP'
    specimens_df['citations']='This study'
    if text_key in df.columns:
        specimens_df['specimen_alternatives']=df[text_key]
    specimens_df['volume']=_iodp_lims_volume(df,specimens)
    # df has a row per measurement: keep one row per specimen, sample and site
    specimens_df = specimens_df.drop_duplicates(subset='specimen')
    samples_df = samples_df.drop_duplicates(subset='sample')
    sites_df = sites_df.drop_duplicates(subset='site')
    # fill in the np.nan with blanks
    specimens_df = specimens_df.astype(object).fillna("")
    samples_df = samples_df.astype(object).fillna("")
    sites_df = sites_df.astype(object).fillna("")
    # save the files in the designated spots spec_out, samp_out, site_out and loc_out
    spec_dicts = specimens_df.to_dict('records')
    pmag.magic_write(spec_out, spec_dicts, 'specimens')
    samp_dicts = samples_df.to_dict('records')
    pmag.magic_write(samp_out, samp_dicts, 'samples')
    site_dicts = sites_df.to_dict('records')
    pmag.magic_write(site_out, site_dicts, 'sites')

    return holes[0],specimens

def iodp_srm_lore(srm_file, dir_path=".", input_dir_path="",noave=False,comp_depth_key="",\
                  meas_file="srm_arch_measurements.txt", spec_file="srm_arch_specimens.txt",\
                  samp_file='srm_arch_samples.txt',site_file='srm_arch_sites.txt',lat="",lon=""):
    """
    Convert IODP archive half measurement files into MagIC file(s).

    Directions and magnetizations (magn_volume) are the background and drift
    corrected ones. LIMS gives moments only for the raw data, so magn_moment is
    magn_volume times the volume of the specimen: raw moment / raw intensity, the
    volume sensed by the pickup coils.

    Parameters
    ----------
    srm_file : str
        input csv file downloaded from LIMS online repository
    dir_path : str
        output directory, default "."
    input_dir_path : str
        input file directory IF different from dir_path, default ""
    meas_file : str
        output measurement file name, default "measurements.txt"
    spec_file : str
        specimens file name as output file - these specimens are not already in the specimen table
        created by iodp_samples_csv
    samp_file : str
       samples file name as output file - these  are not already in the specimen table
        created by iodp_samples_csv
    site_file : str
        sites file name as output file - these are not already in the samples table
    noave : Boolean
        if False, average replicate measurements
    comp_depth_key : str
        column of the composite depth (CCSF), default "": the CCSF column of
        the file, if it has one (see iodp_composite_depth_key). core_depth is
        the depth CSF-A, and CSF-A or CSF-B is never written to composite_depth.

    Returns
    --------
    type - Tuple : (True or False indicating if conversion was successful, meas_file name written)
    """
    # initialize defaults
    version_num = pmag.get_version()
    # format variables
    input_dir_path, output_dir_path = pmag.fix_directories(input_dir_path, dir_path)
    # convert cc to m^3
    meas_reqd_columns=['specimen','measurement','experiment','sequence','quality','method_codes',\
                       'instrument_codes','citations',\
                       'treat_temp','treat_ac_field','treat_dc_field',\
                      'treat_dc_field_phi','treat_dc_field_theta','meas_temp',\
                      'dir_dec','dir_inc','magn_moment','magn_volume',\
                       'description','timestamp','software_packages',\
                       'external_database_ids','treat_step_num','meas_n_orient']
    srm_file = pmag.resolve_file_name(srm_file, input_dir_path)
    if not os.path.isfile(srm_file):
        print('-W- input file not found:', srm_file)
        return False, 'input file not found: ' + srm_file
    spec_file = pmag.resolve_file_name(spec_file, dir_path)
    in_df=pd.read_csv(srm_file,header=0)
    in_df.columns=[iodp_header_label(col) for col in in_df.columns]
    lore_columns=['Timestamp (UTC)','Treatment Type','Treatment Value','Test No.',
                  'Declination background & drift corrected (deg)',
                  'Inclination background & drift corrected (deg)',
                  'Intensity background & drift corrected (A/m)']
    missing=[col for col in lore_columns if col not in in_df.columns]
    if missing:
        print('-W- missing columns:', missing)
        return False, 'Could not find the LORE columns {} in {}; for older LIMS files use convert_2_magic.iodp_srm'.format(missing, srm_file)
    in_df.drop_duplicates(inplace=True)
    # keep the order of measurement, so that only consecutive measurements of a
    # position at the same step are averaged, not those of different runs
    in_df.sort_values(by='Timestamp (UTC)',key=pd.to_datetime,kind='stable',inplace=True)
    if len(in_df)==0:
        print ('you must download a csv file from the LIMS database and place it in your input_dir_path')
        return False, 'you must download a csv file from the LIMS database and place it in your input_dir_path'
    measurements_df=pd.DataFrame(columns=meas_reqd_columns)
    meas_out = os.path.join(output_dir_path, meas_file)
    hole,srm_specimens=iodp_samples_srm(in_df, spec_file=spec_file,samp_file=samp_file,site_file=site_file,\
                                        dir_path=dir_path,input_dir_path=input_dir_path,\
                                        comp_depth_key=comp_depth_key,lat=lat,lon=lon)
    # assume only one hole
    # set up defaults
    measurements_df['specimen']=srm_specimens
    if 'Test comments' in in_df.columns: 
        measurements_df['comment']=in_df['Test comments'] # temporary column
    else:
        measurements_df['comment']=""
    measurements_df['quality']='g'
    measurements_df['citations']='This study'
    measurements_df['meas_temp']=273
    measurements_df['software_packages']=version_num
    measurements_df["treat_temp"] = '%8.3e' % (273)  # room temp in kelvin
    measurements_df["meas_temp"] = '%8.3e' % (273)  # room temp in kelvin
    measurements_df["treat_ac_field"] = '0'
    measurements_df["treat_dc_field"] = '0'
    measurements_df["treat_dc_field_phi"] = '0'
    measurements_df["treat_dc_field_theta"] = '0'
    measurements_df["standard"] = 'u'  # assume all data are "good"
    measurements_df["dir_csd"] = '0'  # assume all data are "good"
    measurements_df["method_codes"] = 'LT-NO' # assume all are NRMs
    measurements_df['instrument_codes']="IODP-SRM" # assume all measurements on shipboard 2G
    measurements_df['treat_step_num']='0' # assign a number
    measurements_df['meas_n_orient']=1 # at least one orientation
    measurements_df['timestamp']=pd.to_datetime(\
                               in_df['Timestamp (UTC)']).dt.strftime("%Y-%m-%dT%H:%M:%S")+'Z'
    measurements_df['dir_dec']=in_df['Declination background & drift corrected (deg)'] # declination
    measurements_df['dir_inc']=in_df['Inclination background & drift corrected (deg)'] # inclination
    measurements_df['magn_volume']=in_df['Intensity background & drift corrected (A/m)'] # magnetization
    volume=_iodp_lims_volume(in_df,srm_specimens)
    if volume.isna().any():
        print('-W- {}: no volume for {} of {} measurements; their moments are left blank'.format(
            os.path.basename(srm_file), volume.isna().sum(), len(volume)))
    measurements_df['magn_moment']=measurements_df['magn_volume']*volume # moment in Am^2
    measurements_df['description']=in_df['Treatment Type'] # temporary column
    measurements_df['treat_ac_field']=in_df['Treatment Value']*1e-3 # assume all treatments are AF
    measurements_df.loc[measurements_df['description']=='IN-LINE AF DEMAG',\
                        'method_codes']='LT-AF-Z'
    measurements_df.loc[measurements_df['description']=='IN-LINE AF DEMAG',\
                        'instrument_codes']='IODP-SRM:IODP-SRM-AF'
    measurements_df['external_database_ids']='LORE['+in_df['Test No.'].astype('str')+']'

    measurements_df = measurements_df.astype(object).fillna("")
    measurements_df['description']=measurements_df['description']+':'+measurements_df['comment']
    measurements_df.drop(columns=['comment'],inplace=True)

    meas_dicts = measurements_df.to_dict('records')
    meas_dicts=pmag.measurements_methods3(meas_dicts,noave=noave)
    pmag.magic_write(meas_out, meas_dicts, 'measurements')
    return True, meas_out


def iodp_header_label(label):
    """
    Bring a column label of an IODP LIMS export to the spelling the IODP
    converters look up.

    LIMS exports give the unit of an angle as (deg) or (\u00b0), and a UTF-8 file
    read as Latin-1 or cp1252 gives (\u00c2\u00b0); the degree sign is spelled
    'deg'. The exports IODP publishes on Zenodo (e.g. Exp. 352,
    10.5281/zenodo.7502606; Exp. 374, 10.5281/zenodo.6515885) write
    "background tray corrected", "background and drift corrected" and (Am^2)
    where the shipboard and LORE exports write "background & tray corrected",
    "background & drift corrected" and (Am\u00b2); these are spelled as the latter.

    Args:
        label (str): column label as read from the file

    Returns:
        str: the label in the spelling the converters use
    """
    label = label.replace('\u00c2\u00b0', 'deg').replace('\u00b0', 'deg')
    label = label.replace('background and drift corrected', 'background & drift corrected')
    label = label.replace('background tray corrected', 'background & tray corrected')
    return label.replace('(Am^2)', '(Am\u00b2)')


def iodp_composite_depth_key(columns, comp_depth_key=""):
    """
    The column of an IODP file that holds the composite depth (MagIC
    composite_depth).

    In the IODP depth scales (IODP Depth Scales Terminology, version 2.0,
    IODP-MI, April 2011) CSF-A and CSF-B are core depths below seafloor of a
    single hole: CSF-A places each core from the top of its cored interval and
    allows overlap, CSF-B compresses cores with recovery above 100% into their
    cored interval. CCSF (core composite depth below seafloor) is the scale
    built by correlating the cores of adjacent holes, the composite depth
    that MagIC composite_depth holds; expeditions name its variants CCSF-A,
    CCSF-D and so on. core_depth is CSF-A, and a CSF-A or CSF-B column is
    never taken as the composite depth.

    Args:
        columns (list of str): column labels of the file
        comp_depth_key (str): the column to use, default "": the first column
            with CCSF in its label (a top depth where the file gives top and
            bottom depths). A CSF-A or CSF-B column, or a column the file does
            not have, is set aside with a warning and the CCSF column of the
            file, if any, is used.

    Returns:
        tuple: (the column, "" if the file has no composite depth; a list of
        warnings)
    """
    columns = [str(col).strip('"').strip("'") for col in columns]
    warnings = []
    if comp_depth_key:
        if re.search(r'(?<!C)CSF-[AB]\b', comp_depth_key):
            warnings.append('{} is a core depth of a single hole (CSF-A or CSF-B), not a composite depth; '
                            'composite_depth is taken from a CCSF column, if the file has one'.format(comp_depth_key))
        elif comp_depth_key in columns:
            return comp_depth_key, warnings
        else:
            warnings.append('no column {}; composite_depth is taken from a CCSF column, if the file has '
                            'one'.format(comp_depth_key))
    candidates = [col for col in columns if 'CCSF' in col.upper() and not re.search(r'\bbot', col, re.I)]
    tops = [col for col in candidates if re.search(r'\btop', col, re.I)]
    candidates = tops or candidates
    if not candidates:
        return "", warnings
    if len(candidates) > 1:
        warnings.append('composite_depth is from {}; the file also has {} (choose another with '
                        'comp_depth_key)'.format(candidates[0], ', '.join(candidates[1:])))
    return candidates[0], warnings


### IODP_srm_magic conversion (old)

def iodp_srm(csv_file="", dir_path=".", input_dir_path="",
             meas_file="measurements.txt", spec_file="specimens.txt",
             samp_file="samples.txt", site_file="sites.txt", loc_file="locations.txt",
             lat="", lon="", noave=0, comp_depth_key=""):

    """
    Converts IODP LIMS and LORE SRM archive half sample format files
    to measurements format files.

    The magnetization (magn_volume) is the corrected intensity of the file. The
    specimen volume is the one LIMS used for it, raw moment / raw intensity (the
    "Sample volume" column if the file has no moments), and magn_moment is their
    product; both are left blank if the file has neither.

    Where the file gives the depth of each interval (Depth CSF-A (m)), the
    interval is the specimen, the sample and the site, and the site has that
    depth (core_depth), as iodp_srm_lore writes a LORE file, and the composite
    depth (composite_depth) where the file has a CCSF column. In a file without
    depths the samples are cores and the sites are holes.

    Parameters
    ----------
    csv_file : str
        input csv file, default ""
        if no file name is provided, find any .csv files in the provided dir_path
    dir_path : str
        working directory, default "."
    input_dir_path : str
        input file directory IF different from dir_path, default ""
    meas_file : str
        output measurement file name, default "measurements.txt"
    spec_file : str
        output specimen file name, default "specimens.txt"
    samp_file: str
        output sample file name, default "samples.txt"
    site_file : str
        output site file name, default "sites.txt"
    loc_file : str
        output location file name, default "locations.txt"
    lat : float
        latitude, default ""
    lon : float
        longitude, default ""
    noave : bool
       do not average duplicate measurements, default False (so by default, DO average)
    comp_depth_key : str
        column of the composite depth (CCSF), default "": the CCSF column of
        the file, if it has one (see iodp_composite_depth_key). CSF-A or CSF-B
        is never written to composite_depth.

    Returns
    --------
    type - Tuple : (True or False indicating if conversion was successful, meas_file name written)

    """

    # helper function

    def pad_year(date, ind, warn=False, fname=''):
        """
        Parameters
        ----------
        Date: str
            date as colon-delimited string, i.e. 04:10:2015:06:45:00
        ind: int
            index of year position
        warn : bool (default False)
            verbose or not
        fname: str (default '')
            filename for more informative warning

        Returns
        ---------
        new_date: str
           date as colon-delimited,
           with year padded if it wasn't before
        """
        date_list = date.split(':')
        year = date_list[ind]
        if len(year) == 2:
            padded_year = '20' + year
            date_list[ind] = padded_year
            if warn:
                print('-W- Ambiguous year "{}" in {}.'.format(year, fname))
                print('    Assuming {}.'.format(padded_year))
        new_date = ':'.join(date_list)
        if new_date != date and warn:
            print('    Date translated to {}'.format(new_date))
        return new_date


    # initialize defaults
    version_num = pmag.get_version()
    citations = "This study"
    demag = 'NRM'
    depth_method = 'a'
    # format variables
    input_dir_path, output_dir_path = pmag.fix_directories(input_dir_path, dir_path)
    if csv_file == "":
        # read in list of files to import
        filelist = os.listdir(input_dir_path)
    else:
        filelist = [csv_file]

    # parsing the data
    MeasRecs, SpecRecs, SampRecs, SiteRecs, LocRecs = [], [], [], [], []
    # names already in the specimens, samples, sites and locations records
    specimens, samples, sites, locations = set(), set(), set(), set()
    file_found = False
    for f in filelist:  # parse each file
        year_warning = True
        if f[-3:].lower() == 'csv':
            print('processing:', f)
            file_found = True
            # get correct full filename and read data
            fname = pmag.resolve_file_name(f, input_dir_path)
            full_file = open(fname)
            file_input = full_file.readlines()
            full_file.close()
            keys = file_input[0].replace('\n', '').split(
                ',')  # splits on underscores
            keys = [iodp_header_label(k.strip('"')) for k in keys]
            if "Interval Top (cm) on SHLF" in keys:
                interval_key = "Interval Top (cm) on SHLF"
            elif " Interval Bot (cm) on SECT" in keys:
                interval_key = " Interval Bot (cm) on SECT"
            elif "Offset (cm)" in keys:
                interval_key = "Offset (cm)"
            else:
                print("couldn't find interval or offset amount")
                return False, "couldn't find interval or offset amount in " + f
            # the depth of each interval, where the file has it
            depth_key = next((k for k in keys if k.startswith("Depth CSF-A")), "")
            comp_key, warnings = iodp_composite_depth_key(keys, comp_depth_key)
            for warning in warnings:
                print('-W-', warning)
            if "Demag level (mT)" in keys:
                demag_key = "Demag level (mT)"
            elif "Demag Level (mT)" in keys:
                demag_key = "Demag Level (mT)"
            elif "Treatment Value" in keys:
                demag_key = "Treatment Value"
            else:
                print("couldn't find demag type")
                return False, "couldn't find demag type in " + f
            # Get inclination key
            if "Inclination (Tray- and Bkgrd-Corrected) (deg)" in keys:
                inc_key = "Inclination (Tray- and Bkgrd-Corrected) (deg)"
            elif "Inclination background + tray corrected  (deg)" in keys:
                inc_key = "Inclination background + tray corrected  (deg)"
            elif "Inclination background &amp; tray corrected (deg)" in keys:
                inc_key = "Inclination background &amp; tray corrected (deg)"
            elif "Inclination background & tray corrected (deg)" in keys:
                inc_key = "Inclination background & tray corrected (deg)"
            elif "Inclination background & drift corrected (deg)" in keys:
                inc_key = "Inclination background & drift corrected (deg)"
            else:
                print("couldn't find inclination")
                return False, "couldn't find inclination in " + f
            # get declination key
            if "Declination (Tray- and Bkgrd-Corrected) (deg)" in keys:
                dec_key = "Declination (Tray- and Bkgrd-Corrected) (deg)"
            elif "Declination background + tray corrected (deg)" in keys:
                dec_key = "Declination background + tray corrected (deg)"
            elif "Declination background &amp; tray corrected (deg)" in keys:
                dec_key = "Declination background &amp; tray corrected (deg)"
            elif "Declination background & tray corrected (deg)" in keys:
                dec_key = "Declination background & tray corrected (deg)"
            elif "Declination background & drift corrected (deg)" in keys:
                dec_key = "Declination background & drift corrected (deg)"
            else:
                print("couldn't find declination")
                return False, "couldn't find declination in " + f
            if "Intensity (Tray- and Bkgrd-Corrected) (A/m)" in keys:
                int_key = "Intensity (Tray- and Bkgrd-Corrected) (A/m)"
            elif "Intensity background + tray corrected  (A/m)" in keys:
                int_key = "Intensity background + tray corrected  (A/m)"
            elif "Intensity background &amp; tray corrected (A/m)" in keys:
                int_key = "Intensity background &amp; tray corrected (A/m)"
            elif "Intensity background & tray corrected (A/m)" in keys:
                int_key = "Intensity background & tray corrected (A/m)"
            elif "Intensity background & drift corrected (A/m)" in keys:
                int_key = "Intensity background & drift corrected (A/m)"
            else:
                print("couldn't find magnetic moment")
                return False, "couldn't find magnetic moment in " + f
            if "Core Type" in keys:
                core_type = "Core Type"
            elif "Type" in keys:
                core_type = "Type"
            else:
                print("couldn't find core type")
                return False, "couldn't find core type in " + f
            if 'Run Number' in keys:
                run_number_key = 'Run Number'
            elif 'Test No.' in keys:
                run_number_key = 'Test No.'
            else:
                run_number_key = ""
                print("couldn't find run number")
            if 'Test Changed On' in keys:
                date_key = 'Test Changed On'
            elif "Timestamp (UTC)" in keys:
                date_key = "Timestamp (UTC)"
            else:
                print("couldn't find timestamp")
                return False, "couldn't find timestamp in " + f
            if "Section" in keys:
                sect_key = "Section"
            elif "Sect" in keys:
                sect_key = "Sect"
            else:
                print("couldn't find section number")
                return False, "couldn't find section number in " + f
            if 'Section Half' in keys:
                half_key = 'Section Half'
            elif "A/W" in keys:
                half_key = "A/W"
            else:
                print("couldn't find half number")
                return False, "couldn't find half number in " + f
            if "Text ID" in keys:
                text_id = "Text ID"
            elif "Text Id" in keys:
                text_id = "Text Id"
            else:
                print("couldn't find ID number")
                return False, "couldn't find ID number in " + f
            # treatment type and value columns, where the file has them
            # ("Treatment Type", "Treatment type", "Treatment Value (mT or degC)", ...)
            treat_type_key, treat_value_key = "", ""
            for k in keys:
                if k.lower() == 'treatment type':
                    treat_type_key = k
                elif k.lower().startswith('treatment value') and not treat_value_key:
                    treat_value_key = k
            # the columns that give the volume LIMS used
            volume_keys = [k for k in keys if k.startswith(
                ('Magnetic moment ', 'Intensity raw', 'Sample volume'))]
            volume_rows = []
            first_meas = len(MeasRecs)
            for line in file_input[1:]:
                InRec = {}
                test = 0
                recs = line.split(',')
                for k in range(len(keys)):
                    if len(recs) == len(keys):
                        InRec[keys[k]] = line.split(',')[k].strip(""" " ' """)
                if 'Exp' in list(InRec.keys()) and InRec['Exp'] != "":
                    # get rid of pesky blank lines (why is this a thing?)
                    test = 1
                if not test:
                    continue
                run_number = ""
                inst = "IODP-SRM"
                MeasRec, SpecRec, SampRec, SiteRec, LocRec = {}, {}, {}, {}, {}
                expedition = InRec['Exp']
                location = InRec['Site']+InRec['Hole']
# Maintain backward compatibility for the ever-changing LIMS format (Argh!)
                while len(InRec['Core']) < 3:
                    InRec['Core'] = '0'+InRec['Core']
                # assume discrete sample
                if "Last Tray Measurment" in list(InRec.keys()) and "SHLF" not in InRec[text_id] or 'dscr' in csv_file:
                    specimen = expedition+'-'+location+'-' + \
                        InRec['Core']+InRec[core_type]+"-"+InRec[sect_key] + \
                        '-'+InRec[half_key]+'-'+str(InRec[interval_key])
                else:  # mark as continuous measurements
                    specimen = expedition+'-'+location+'-' + \
                        InRec['Core']+InRec[core_type]+"_"+InRec[sect_key] + \
                        InRec[half_key]+'-'+str(InRec[interval_key])
                sample = expedition+'-'+location + \
                    '-'+InRec['Core']+InRec[core_type]
                site = expedition+'-'+location
                core_depth = InRec.get(depth_key, "") if depth_key else ""
                composite = InRec.get(comp_key, "") if comp_key else ""
                if core_depth != "" or composite != "":
                    # a site with its depth for each interval, as iodp_srm_lore writes them
                    sample, site = specimen, specimen

                if not InRec[dec_key] or not InRec[inc_key]:
                    print("No dec or inc found for specimen %s, skipping" % specimen)
                    continue

                if specimen != "" and specimen not in specimens:
                    specimens.add(specimen)
                    SpecRec['specimen'] = specimen
                    SpecRec['sample'] = sample
                    SpecRec['citations'] = citations
                    SpecRec['volume'] = ''
                    SpecRec['specimen_alternatives'] = InRec[text_id]
                    SpecRecs.append(SpecRec)
                if sample != "" and sample not in samples:
                    samples.add(sample)
                    SampRec['sample'] = sample
                    SampRec['site'] = site
                    SampRec['citations'] = citations
                    SampRec['azimuth'] = '0'
                    SampRec['dip'] = '0'
                    if "SHLF" not in InRec[text_id]:
                        SampRec['method_codes'] = 'FS-C-DRILL-IODP:SP-SS-C:SO-V'
                    else:
                        SampRec['method_codes'] = 'FS-C-DRILL-IODP:SO-V'
                    SampRecs.append(SampRec)
                if site != "" and site not in sites:
                    sites.add(site)
                    SiteRec['site'] = site
                    SiteRec['location'] = location
                    SiteRec['citations'] = citations
                    SiteRec['lat'] = lat
                    SiteRec['lon'] = lon
                    if core_depth != "":
                        SiteRec['core_depth'] = core_depth
                    if composite != "":
                        SiteRec['composite_depth'] = composite
                    SiteRecs.append(SiteRec)
                if location != "" and location not in locations:
                    locations.add(location)
                    LocRec['location'] = location
                    LocRec['citations'] = citations
                    LocRec['expedition_name'] = expedition
                    LocRec['lat_n'] = lat
                    LocRec['lon_e'] = lon
                    LocRec['lat_s'] = lat
                    LocRec['lon_w'] = lon
                    LocRecs.append(LocRec)

                MeasRec['specimen'] = specimen
                MeasRec['software_packages'] = version_num
                MeasRec["treat_temp"] = '%8.3e' % (273)  # room temp in kelvin
                MeasRec["meas_temp"] = '%8.3e' % (273)  # room temp in kelvin
                MeasRec["treat_ac_field"] = 0
                MeasRec["treat_dc_field"] = '0'
                MeasRec["treat_dc_field_phi"] = '0'
                MeasRec["treat_dc_field_theta"] = '0'
                MeasRec["quality"] = 'g'  # assume all data are "good"
                MeasRec["standard"] = 'u'  # assume all data are "good"
                if run_number_key in list(InRec.keys()) and InRec[run_number_key] != "":
                    run_number = InRec[run_number_key]
                # date time is second line of file
                datestamp = InRec[date_key].split()
                if '/' in datestamp[0]:
                    # break into month day year
                    mmddyy = datestamp[0].split('/')
                    if len(mmddyy[0]) == 1:
                        mmddyy[0] = '0'+mmddyy[0]  # make 2 characters
                    if len(mmddyy[1]) == 1:
                        mmddyy[1] = '0'+mmddyy[1]  # make 2 characters
                    if len(mmddyy[2]) == 1:
                        mmddyy[2] = '0'+mmddyy[2]  # make 2 characters
                    if len(datestamp[1]) == 1:
                        datestamp[1] = '0'+datestamp[1]  # make 2 characters
                    hour, minute = datestamp[1].split(':')
                    if len(hour) == 1:
                        hour = '0' + hour
                    date = mmddyy[0]+':'+mmddyy[1]+":" + \
                        mmddyy[2] + ':' + hour + ":" + minute + ":00"
                    #date=mmddyy[2] + ':'+mmddyy[0]+":"+mmddyy[1] +':' + hour + ":" + minute + ":00"
                if '-' in datestamp[0]:
                    # break into month day year
                    mmddyy = datestamp[0].split('-')
                    date = mmddyy[0]+':'+mmddyy[1]+":" + \
                        mmddyy[2] + ':' + datestamp[1]+":0"
                if len(date.split(":")) > 6:
                    date = date[:-2]
                # try with month:day:year
                try:
                    utc_dt = datetime.datetime.strptime(
                        date, "%m:%d:%Y:%H:%M:%S")
                except ValueError:
                    # try with year:month:day
                    try:
                        utc_dt = datetime.datetime.strptime(
                            date, "%Y:%m:%d:%H:%M:%S")
                    except ValueError:
                        # if all else fails, assume the year is in the third position
                        # and try padding with '20'
                        new_date = pad_year(
                            date, ind=2, warn=year_warning, fname=os.path.split(f)[1])
                        utc_dt = datetime.datetime.strptime(
                            new_date, "%m:%d:%Y:%H:%M:%S")
                        # only give warning once per csv file
                        year_warning = False
                MeasRec['timestamp'] = utc_dt.strftime("%Y-%m-%dT%H:%M:%S")+"Z"
                MeasRec["method_codes"] = 'LT-NO'
                treat_type = InRec[treat_type_key].upper() if treat_type_key else ""
                # the level is in the treatment value column where there is one,
                # else in the demag level column
                has_value = treat_value_key != "" and InRec[treat_value_key] != ""
                value_key = treat_value_key if has_value else demag_key
                if treat_type != "":
                    # test for AF before thermal: "Alternating Frequency" contains a T
                    if 'ALTERNATING FREQUENCY' in treat_type:
                        MeasRec['method_codes'] = 'LT-AF-Z'
                        inst = inst+':IODP-DTECH'  # measured on shipboard Dtech D2000
                        treatment_value = float(
                            InRec[value_key])*1e-3  # convert mT => T
                        # AF demag in treat mT => T
                        MeasRec["treat_ac_field"] = treatment_value
                    elif "AF" in treat_type:
                        MeasRec['method_codes'] = 'LT-AF-Z'
                        inst = inst+':IODP-SRM-AF'  # measured on shipboard in-line 2G AF
                        treatment_value = float(
                            InRec[value_key].strip('"'))*1e-3  # convert mT => T
                        # AF demag in treat mT => T
                        MeasRec["treat_ac_field"] = treatment_value
                    elif "T" in treat_type:
                        MeasRec['method_codes'] = 'LT-T-Z'
                        inst = inst+':IODP-TDS'  # measured on shipboard Schonstedt thermal demagnetizer
                        if not has_value:
                            print("-W- Couldn't find column for Treatment Value")
                            treatment_value = ""
                        else:
                            treatment_value = float(InRec[value_key])+273  # convert C => K
                        MeasRec["treat_temp"] = str(treatment_value)
                elif InRec[demag_key] != "0":
                    MeasRec['method_codes'] = 'LT-AF-Z'
                    inst = inst+':IODP-SRM-AF'  # measured on shipboard in-line 2G AF
                    try:
                        treatment_value = float(
                            InRec[demag_key])*1e-3  # convert mT => T
                    except ValueError:
                        print("Couldn't determine treatment value was given treatment value of %s and demag key %s; setting to blank you will have to manually correct this (or fix it)" % (
                            InRec[demag_key], demag_key))
                        treatment_value = ''
                    # AF demag in treat mT => T
                    MeasRec["treat_ac_field"] = treatment_value
                MeasRec["standard"] = 'u'  # assume all data are "good"
                if run_number != "":
                    MeasRec['external_database_ids'] = 'LIMS[' + run_number + ']'
                else:
                    MeasRec['external_database_ids'] = ""
                MeasRec['dir_inc'] = InRec[inc_key]
                MeasRec['dir_dec'] = InRec[dec_key]
                MeasRec['magn_moment'] = ''
                try:
                    MeasRec['magn_volume'] = float(InRec[int_key])
                except ValueError:
                    MeasRec['magn_volume'] = ''
                    print("couldn't find magnetic moment for specimen %s and int_key %s; leaving this field blank you'll have to fix this manually" % (
                        specimen, int_key))
                MeasRec['instrument_codes'] = inst
                MeasRec['treat_step_num'] = 0
                MeasRec['dir_csd'] = '0'
                MeasRec['meas_n_orient'] = ''
                MeasRecs.append(MeasRec)
                volume_rows.append([InRec[k] for k in volume_keys])
            # moments from the intensities (A/m) and volumes (m^3)
            measured = pd.Series([rec['specimen'] for rec in MeasRecs[first_meas:]], dtype=object)
            volumes = _iodp_lims_volume(pd.DataFrame(volume_rows, columns=volume_keys), measured)
            for rec, volume in zip(MeasRecs[first_meas:], volumes):
                if rec['magn_volume'] != '' and not np.isnan(volume):
                    rec['magn_moment'] = '%8.3e' % (rec['magn_volume'] * volume)
            volume_of = dict(zip(measured, volumes))
            for SpecRec in SpecRecs:
                if SpecRec['volume'] == '' and not np.isnan(volume_of.get(SpecRec['specimen'], np.nan)):
                    SpecRec['volume'] = volume_of[SpecRec['specimen']]
            if volumes.isna().any():
                print('-W- {}: no volume for {} of {} measurements; their moments are left blank'.format(
                    f, volumes.isna().sum(), len(volumes)))
    if not file_found:
        print("No .csv files were found")
        return (False, "No .csv files were found")

    MeasOuts = pmag.measurements_methods3(MeasRecs, noave)
    _fill_required_codes(SpecRecs, SampRecs, MeasOuts, citations)
    con = cb.Contribution(output_dir_path, read_tables=[])

    con.add_magic_table_from_data(dtype='specimens', data=SpecRecs)
    con.add_magic_table_from_data(dtype='samples', data=SampRecs)
    con.add_magic_table_from_data(dtype='sites', data=SiteRecs)
    con.add_magic_table_from_data(dtype='locations', data=LocRecs)
    con.add_magic_table_from_data(dtype='measurements', data=MeasOuts)

    con.write_table_to_file('specimens', custom_name=spec_file,dir_path=dir_path)
    con.write_table_to_file('samples', custom_name=samp_file,dir_path=dir_path)
    con.write_table_to_file('sites', custom_name=site_file,dir_path=dir_path)
    con.write_table_to_file('locations', custom_name=loc_file,dir_path=dir_path)
    con.write_table_to_file('measurements', custom_name=meas_file,dir_path=dir_path)

    return (True, meas_file)

### IRM_magic conversion

def irm(mag_file, output_dir_path="./", input_dir_path="./", citation="This study",
        meas_file="measurements", spec_file="specimens", samp_file="samples.txt", 
        site_file="sites.txt", loc_file="locations.txt", MPMSdc_type=0):

    """
    Convert a IRM excel data export file to MagIC file(s)

    Parameters
    ----------
    mag_file : str
        input file name
    dir_path : str
        working directory, default "."
    input_dir_path : str
        input file directory IF different from dir_path, default ""
    meas_file : str
        output measurement file name, default "measurements.txt"
    spec_file : str
        output specimen file name, default "specimens.txt"
    samp_file: str
        output sample file name, default "samples.txt"
    site_file : str
        output site file name, default "sites.txt"
    loc_file : str
        output location file name, default "locations.txt"

    """
    print("start")

    f = pd.ExcelFile(mag_file)
    sequence=1
    meas=pd.DataFrame()
    meas_file_list=""
    speci_file_list=""
    for sheet_name in f.sheet_names:
        # create specimens table 
        if sheet_name == "Specimen Info":
            print("Sheet Name:",sheet_name)
            spec_info = f.parse(sheet_name=sheet_name)
            spec_info.drop(0,inplace=True)
# not needed?            specId=spec_info['Specimen_ID']
            # Set up columns in the order as they appear in the IRM 'Specimen Info' worksheet
            SpecRecs=pd.DataFrame()
            SpecRecs['specimen']=spec_info['Specimen_ID']
            SpecRecs['specimen_alternatives']=spec_info['Key']
            SpecRecs['sample']=spec_info['Sample']
            SpecRecs['analysts']=spec_info['Specimen_owner']
            SpecRecs['description']=spec_info['Specimen_description']
            SpecRecs['']=spec_info['Specimen_azimuth'] # need to check orientation parameters from IRM
            SpecRecs['']=[90-element for element in spec_info['Specimen_plunge']] # need to check orientation parameters from IRM
            SpecRecs['volume']=[element*1e-6 for element in spec_info['Specimen_volume']]
            SpecRecs['weight']=[element*1e-3 for element in spec_info['Specimen_mass[g]']]
        # Other columns in the IRM worksheet currently not used
        #    SpecRecs['']=spec_info['Expedition']
        #    SpecRecs['']=spec_info['Z_coordinate']
        #    SpecRecs['']=spec_info['Batch_ID']
        #    SpecRecs['']=spec_info['synthetic_material']
        #    SpecRecs['']=spec_info['mineral']
        #    SpecRecs['']=spec_info['Specimen_length[cm]']
        #    SpecRecs['']=spec_info['Specimen_area[cm2]']
        #    SpecRecs['igsn_parent']=spec_info['IGSN_parent']
            SpecRecs['igsn']=spec_info['IGSN']
            SpecRecs['method_codes']=['Add method codes here'] * len(spec_info.index)
            SpecRecs['citations']=[citation] * len(spec_info.index)
            df=pd.DataFrame(data=SpecRecs)
            file=open(spec_file+"_SpecInfo.txt","w")
            file.write("tab\tspecimens\n")
            file.close()
            speci_file_list=speci_file_list + spec_file +"_SpecInfo.txt "
            df.to_csv(spec_file+"_SpecInfo.txt",sep='\t',index=False,mode='a')

        #   create and write out samples table
            temp_dict={}
            temp_dict['sample']=spec_info['Sample']
            temp_dict['site']=spec_info['Site']
            temp_dict['citations']=SpecRecs['citations']
            temp_dict['method_codes']=SpecRecs['method_codes']
            samp_info=pd.DataFrame(data=temp_dict)
            samp_info.drop_duplicates(inplace=True)
            file=open(samp_file,"w")
            file.write("tab\tsamples\n")
            file.close()
            samp_info.to_csv(samp_file,sep='\t',index=False,mode='a')

        #   create and write out sites table

            del temp_dict['sample']
            temp_dict['location']=spec_info['Locality']
            temp_dict['geologic_classes']=[''] * len(spec_info.index)
            temp_dict['geologic_types']=[''] * len(spec_info.index)
            temp_dict['lithologies']=[''] * len(spec_info.index)
            temp_dict['lat']=[''] * len(spec_info.index)
            temp_dict['lon']=[''] * len(spec_info.index)
            temp_dict['age']=[''] * len(spec_info.index)
            temp_dict['age_sigma']=[''] * len(spec_info.index)
            temp_dict['age_unit']=[''] * len(spec_info.index)
            temp_dict['age_low']=[''] * len(spec_info.index)
            temp_dict['age_high']=[''] * len(spec_info.index)
            temp_dict['citations']=SpecRecs['citations']
            temp_dict['method_codes']=SpecRecs['method_codes']
            site_info=pd.DataFrame(data=temp_dict)
            site_info.drop_duplicates(inplace=True)
            file=open(site_file,"w")
            file.write("tab\tsites\n")
            file.close()
            site_info.to_csv(site_file,sep='\t',index=False,mode='a')

        #   create and write out locations table

            del temp_dict['site']
            del temp_dict['geologic_types']
            del temp_dict['lat']
            del temp_dict['lon']
            temp_dict['location_type']=[''] * len(spec_info.index)
            temp_dict['lat_n']=[''] * len(spec_info.index)
            temp_dict['lat_s']=[''] * len(spec_info.index)
            temp_dict['lon_w']=[''] * len(spec_info.index)
            temp_dict['lon_e']=[''] * len(spec_info.index)
            loc_info=pd.DataFrame(data=temp_dict)
            loc_info.drop_duplicates(inplace=True)
            file=open(loc_file,"w")
            file.write("tab\tlocations\n")
            file.close()
            loc_info.to_csv(loc_file,sep='\t',index=False,mode='a')

        # Create additional specimens table 
        if sheet_name == "hysteresis properties":
            print("Sheet Name:",sheet_name)
            info = f.parse(sheet_name=sheet_name)
            info.drop(0,inplace=True)
            SpecRecs=pd.DataFrame()
            SpecRecs['specimen']=info['specimen']
            SpecRecs['sample']=info['specimen']
            # Set up columns in the order as they appear in the IRM 'hysteresis properties' worksheet
            SpecRecs['hyst_ms_mass']=info['Ms [Am/kg]']
            SpecRecs['hyst_mr_mass']=info['Mr [Am/kg]']
            SpecRecs['hyst_bc']=[element*1e-3 for element in info['Bc [mT]']]
            SpecRecs['hyst_bcr']=[element*1e-3 for element in info['Bcr [mT]']]
            SpecRecs['hyst_xhf_mass']=info['Xhf [m3/kg]']
            SpecRecs['meas_temp']=info['T [K]']
            SpecRecs['hyst_bc_offset']=info['loop offset [Am/kg]']
            SpecRecs['instrument_codes']=info['Instrument']
            SpecRecs['description']=info['loop_comment']
            SpecRecs['method_codes']=['LP-X'] * len(info.index)
            SpecRecs['citations']=[citation] * len(info.index)
            df=pd.DataFrame(data=SpecRecs)
            file=open(spec_file+"_hyster_prop.txt","w")
            file.write("tab\tspecimens\n")
            file.close()
            speci_file_list=speci_file_list + spec_file +"_hyster_prop.txt "
            df.to_csv(spec_file+"_hyster_prop.txt",sep='\t',index=False,mode='a')


        if sheet_name == "measurement_history":
            print("Sheet Name:", sheet_name)
            # This table could be used to add date/time to the measurements, but not straight forward
            # Skip for now

        if sheet_name == "Magnon_suscep":
            temp_dict=pd.DataFrame()
            print("Sheet Name:", sheet_name)
            info = f.parse(sheet_name=sheet_name)
            info.drop(0,inplace=True) #remove blank line under headers

            prev_speci="" 
            meas_list=[]
            for row in range(len(info.index)):
                if info.iloc[row,0] != prev_speci:
                    meas_num=1
                    prev_speci=info.iloc[row,0]
                meas_str=str(meas_num)
                meas_list.append(meas_str)
                meas_num+=1
            measdf=pd.DataFrame(data=meas_list,columns=['measurement'])
            info['measlist']=measdf
            
            temp_dict['sequence']= range(sequence,sequence+len(info.index))
            sequence=sequence+len(info.index)+1
            measdf.drop([0],inplace=True) # remove line to match with the Excel DataFrame

            temp_dict['measurement']= info['Specimen'] + "_" + info['Instrument'] + "_" + info['measlist'] 
            temp_dict['experiment']= info['Specimen'] + "_" + info['Instrument']
            temp_dict['specimen']= info['Specimen']
            temp_dict['susc_chi_mass']= info['X [m3/kg]']
            temp_dict['treat_temp']= info['T [K]']
            temp_dict['meas_freq']= info['f [Hz]']
            temp_dict['meas_field_dc']= [element*1e-3 for element in info['Hac [A/m]']]
            temp_dict['quality']='g'
            temp_dict['standard']= 'u'
            temp_dict['method_codes']='LP-X-F'
            temp_dict['instrument_codes']= info['Instrument']
            temp_dict['citations']= citation
            temp_dict['description']= "X` [m3/kg]=" + info["X` [m3/kg]"].astype({"X` [m3/kg]": str}) + ", " +  info['Comment']
#            temp_dict['description']= "X` [m3/kg]= " + str(info["X` [m3/kg]"]) + ", " + info['Comment']
            temp_dict['treat_step_num']= info['measlist']
            temp_dict.drop([0],inplace=True) # remove wierd extra top line NEED TO FIND BETTER FIX 
            meas_info=pd.DataFrame(data=temp_dict)
            file=open(meas_file + "_Magnon.txt","w")
            file.write("tab\tmeasurements\n")
            file.close()
            meas_info.to_csv(meas_file + "_Magnon.txt",sep='\t',index=False,mode="a")
            meas_file_list= meas_file_list + meas_file + "_Magnon.txt " 

        # add to measurements table

        if "hysteresis measurements" in sheet_name:
            temp_dict=pd.DataFrame()
            print("Sheet Name:", sheet_name)
            info = f.parse(sheet_name=sheet_name)
            columns=info.columns
            temperatures=info.iloc[0]
            decs=info.iloc[1]
            incs=info.iloc[2]
            speci_name=columns[1]
            Bapp_col_name="specimen"
            M_BKcor_name='Unnamed: 2'
            Mf_BKcor_name='Unnamed: 3'
            treat_temp=temperatures[1]
            info.drop([0,1,2,3,4],inplace=True) # after getting info in header remove them
            temp_dict['treat_dc_field']= [element*1e-3 for element in info[Bapp_col_name]]  
            temp_dict['magn_mass']= info[M_BKcor_name]  
            temp_dict.dropna(inplace=True)
            temp_dict['description']="Mf_BKcor_name=" + info[Mf_BKcor_name].astype({Mf_BKcor_name: str})
            temp_dict['treat_temp']= treat_temp  
            num_rows=len(temp_dict.index)
            meas_num=[]
            for i in range(1,num_rows+1):
                meas_num.append(str(i))
            temp_dict["meas_num"]=meas_num
            temp_dict['sequence']= range(sequence,sequence+num_rows)
            temp_dict['measurement']= speci_name + "_hysteresis_" + temp_dict['meas_num'] 
            temp_dict['experiment']=  speci_name + "_hysteresis" 
            temp_dict['specimen']= speci_name
            temp_dict['quality']='g'
            temp_dict['standard']= 'u'
            temp_dict['method_codes']='LP-HYS-T'
#            temp_dict['instrument_codes']= ""  # Could get this from measurement history table
            temp_dict['citations']= citation
            sequence=sequence+num_rows+1
            temp_dict['treat_step_num']=temp_dict['meas_num']
            temp_dict.drop(columns=['meas_num'], inplace=True)
            meas_info=pd.DataFrame(data=temp_dict)
            file_sheet_name=sheet_name.replace(' ','_')
            file=open(meas_file + '_' + file_sheet_name + '.txt',"w")
            file.write("tab\tmeasurements\n")
            file.close()
            meas_info.to_csv(meas_file + '_' + file_sheet_name + '.txt',sep='\t',index=False,mode='a')
            meas_file_list= meas_file_list + meas_file + '_' + file_sheet_name + '.txt ' 

            for column_num in range(6,len(columns)-1,6):
                temp_dict=pd.DataFrame()
                speci_name=columns[column_num+1]
                Bapp_col_name="specimen." + str(int(column_num/6))
                M_BKcor_name='Unnamed: ' + str(int(column_num+3))
                Mf_BKcor_name='Unnamed: ' + str(int(column_num+4))
                treat_temp=temperatures[column_num+1]
                temp_dict['treat_dc_field']= info[Bapp_col_name]  
                temp_dict['magn_mass']= info[M_BKcor_name]  
                temp_dict.dropna(inplace=True)
                temp_dict['description']="Mf_BKcor_name=" + info[Mf_BKcor_name].astype({Mf_BKcor_name: str})
                temp_dict['treat_temp']= treat_temp  
                num_rows=len(temp_dict.index)
                meas_num=[]
                for i in range(1,num_rows+1):
                    meas_num.append(str(i))
                temp_dict["meas_num"]=meas_num
                temp_dict['sequence']= range(sequence,sequence+num_rows)
                temp_dict['measurement']= speci_name + "_hysteresis_" + temp_dict['meas_num'] 
                temp_dict['experiment']=  speci_name + "_hysteresis" 
                temp_dict['specimen']= speci_name
                temp_dict['quality']='g'
                temp_dict['standard']= 'u'
                temp_dict['method_codes']='LP-HYS-T'
#                temp_dict['instrument_codes']= ""  # Could get this from measurement history table
                temp_dict['citations']= citation
                sequence=sequence+num_rows+1
                temp_dict['treat_step_num']=temp_dict['meas_num']
                temp_dict.drop(columns=['meas_num'], inplace=True)
                meas_info=pd.DataFrame(data=temp_dict)
                meas_info.to_csv(meas_file + '_hysteresis.txt',sep='\t',index=False,mode='a',header=False)
           
        if "VSM backfield measurements" in sheet_name:
            temp_dict=pd.DataFrame()
            print("Sheet Name:", sheet_name)
            info = f.parse(sheet_name=sheet_name)
            columns=info.columns
            temperatures=info.iloc[0]
            decs=info.iloc[1]
            incs=info.iloc[2]
            speci_name=columns[1]
            Bapp_col="specimen"
            M_col=speci_name
            treat_temp=temperatures[1]
            info.drop([0,1,2,3,4],inplace=True) # after getting info in header remove them
            temp_dict['treat_dc_field']= [element*1e-3 for element in info[Bapp_col]]  
            temp_dict['magn_mass']= info[M_col]  
            temp_dict.dropna(inplace=True)
            temp_dict['treat_temp']= treat_temp  
            num_rows=len(temp_dict.index)
            meas_num=[]
            for i in range(1,num_rows+1):
                meas_num.append(str(i))
            temp_dict["meas_num"]=meas_num
            temp_dict['sequence']= range(sequence,sequence+num_rows)
            temp_dict['measurement']= speci_name + "_VSM_backfield_" + temp_dict['meas_num'] 
            temp_dict['experiment']=  speci_name + "VSM_backfield" 
            temp_dict['specimen']= speci_name
            temp_dict['quality']='g'
            temp_dict['standard']= 'u'
            temp_dict['method_codes']='LP-BCR-BF'
#            temp_dict['instrument_codes']= ""  # Could get this from measurement history table
            temp_dict['citations']= citation
            sequence=sequence+num_rows+1
            temp_dict['treat_step_num']=temp_dict['meas_num']
            temp_dict.drop(columns=['meas_num'], inplace=True)
            meas_info=pd.DataFrame(data=temp_dict)
            file_sheet_name=sheet_name.replace(' ','_')
            file=open(meas_file + '_' + file_sheet_name + '.txt',"w")
            file.write("tab\tmeasurements\n")
            file.close()
            meas_info.to_csv(meas_file + '_' + file_sheet_name + '.txt',sep='\t',index=False,mode='a')
            meas_file_list= meas_file_list + meas_file + '_' + file_sheet_name + '.txt ' 
            for column_num in range(3,len(columns)-1,3):
                temp_dict=pd.DataFrame()
                speci_name=columns[column_num+1]
                Bapp_col="specimen"
                M_col=speci_name
                treat_temp=temperatures[1]
                temp_dict['treat_dc_field']= [element*1e-3 for element in info[Bapp_col]]
                temp_dict['magn_mass']= info[M_col]
                temp_dict.dropna(inplace=True)
                temp_dict['treat_temp']= treat_temp
                num_rows=len(temp_dict.index)
                meas_num=[]
                for i in range(1,num_rows+1):
                    meas_num.append(str(i))
                temp_dict["meas_num"]=meas_num
                temp_dict['sequence']= range(sequence,sequence+num_rows)
                temp_dict['measurement']= speci_name + "_VSM_backfield_" + temp_dict['meas_num']
                temp_dict['experiment']=  speci_name + "VSM_backfield"
                temp_dict['specimen']= speci_name
                temp_dict['quality']='g'
                temp_dict['standard']= 'u'
                temp_dict['method_codes']='LP-BCR-BF'
#                temp_dict['instrument_codes']= ""  # Could get this from measurement history table
                temp_dict['citations']= citation
                sequence=sequence+num_rows+1
                temp_dict['treat_step_num']=temp_dict['meas_num']
                temp_dict.drop(columns=['meas_num'], inplace=True)
                meas_info=pd.DataFrame(data=temp_dict)
                meas_info.to_csv(meas_file + '_' + file_sheet_name + '.txt',sep='\t',index=False,mode='a')

        if sheet_name == "high_T susceptibility":
            temp_dict=pd.DataFrame()
            print("Sheet Name:", sheet_name)
            info = f.parse(sheet_name=sheet_name)
            info.drop(0,inplace=True) #remove units line under headers
            info.drop(1,inplace=True) #remove blank line under headers
            columns=info.columns
            speci_name=columns[1]
            T_col_name="Specimen"
            k_col_name=speci_name
            temp_dict['treat_temp']= info[T_col_name]  
            temp_dict['susc_chi_mass']= info[k_col_name]  
            temp_dict.dropna(inplace=True)
            num_rows=len(temp_dict.index)
            meas_num=[]
            for i in range(1,num_rows+1):
                meas_num.append(str(i))
            temp_dict["meas_num"]=meas_num
            temp_dict['sequence']= range(sequence,sequence+num_rows)
            temp_dict['measurement']= speci_name + "_high_T_k_" + temp_dict['meas_num'] 
            temp_dict['experiment']=  speci_name + "_high_T_k" 
            temp_dict['specimen']= speci_name
            temp_dict['quality']='g'
            temp_dict['standard']= 'u'
            temp_dict['method_codes']='LP-X-T'
            temp_dict['instrument_codes']= "IRM Kappabridge" 
            temp_dict['citations']= citation
            sequence=sequence+num_rows+1
            temp_dict['treat_step_num']=temp_dict['meas_num']
            temp_dict.drop(columns=['meas_num'], inplace=True)
            meas_info=pd.DataFrame(data=temp_dict)
            file=open(meas_file + "_high_T.txt","w")
            file.write("tab\tmeasurements\n")
            file.close()
            meas_info.to_csv(meas_file + "_high_T.txt",sep='\t',index=False,mode='a')
            meas_file_list= meas_file_list + meas_file + '_high_T.txt ' 

            for column_num in range(3,len(columns)-1,3):
                temp_dict=pd.DataFrame()
                speci_name=columns[column_num+1]
                T_col_name="Specimen." + str(int(column_num/3))
                k_col_name=speci_name
                
                temp_dict['treat_temp']= info[T_col_name]  
                temp_dict['susc_chi_mass']= info[k_col_name]  
                temp_dict.dropna(inplace=True)
                num_rows=len(temp_dict.index)
                meas_num=[]
                for i in range(1,num_rows+1):
                    meas_num.append(str(i))
                temp_dict["meas_num"]=meas_num
                temp_dict['sequence']= range(sequence,sequence+num_rows)
                temp_dict['measurement']= speci_name + "_high_T_k_" + temp_dict['meas_num']
                #  * num_rows + [str(range(sequence,sequence+num_rows))] 
                temp_dict['experiment']=  speci_name + "_high_T_k" 
                temp_dict['specimen']= speci_name
                temp_dict['quality']='g'
                temp_dict['standard']= 'u'
                temp_dict['method_codes']='LP-X-T'
                temp_dict['instrument_codes']= "IRM Kappabridge" 
                temp_dict['citations']= citation
                sequence=sequence+num_rows+1
                temp_dict['treat_step_num']=temp_dict['meas_num']
                temp_dict.drop(columns=['meas_num'], inplace=True)

                meas_info=pd.DataFrame(data=temp_dict)
                meas_info.to_csv(meas_file + "_high_T.txt",sep='\t',index=False, mode='a', header=False)

        if sheet_name == "remanence measurements":
            print("Sheet Name:", sheet_name)
            temp_dict=pd.DataFrame()
            info = f.parse(sheet_name=sheet_name)
            columns=info.columns
            prev_speci=""
            meas_num=1
            meas_list=[]
            for row in range(len(info.index)):
                if info.iloc[row,0] != prev_speci:
                    meas_num=1
                    prev_speci=info.iloc[row,0]
                meas_str=str(meas_num)
                meas_list.append(meas_str)
                meas_num+=1
            measdf=pd.DataFrame(data=meas_list,columns=['measurement'])
            info['measlist']=measdf
            info.drop([0],inplace=True) # remove blank line
            measdf.drop([0],inplace=True) # remove line to match with the Excel DataFrame
            temp_dict['measurement']=info["specimen"] + "_remanence_" + info['measlist']
            temp_dict['experiment']=  info["specimen"] + "_remanence" 
            temp_dict['specimen']= info["specimen"]
            temp_dict['magn_x']= info['Mx [Am2]']  
            temp_dict['magn_y']= info['My [Am2]']  
            temp_dict['magn_z']= info['Mz [Am2]']  
            temp_dict['magn_moment']= info['Mtot [Am2]']  
            temp_dict['dir_dec']= info['Dec [deg]']  
            temp_dict['dir_inc']= info['Inc [deg]']  
            temp_dict['magn_mass']= info['Jarm [Am2/kg]']  
            temp_dict['treat_ac_field']= [element*1e-3 for element in info['AF [mT]']]
            temp_dict['treat_temp']=[element+273.15 for element in info['T [C]']]
            temp_dict['treat_dc_field']= info['Hdc [mT]']  
            temp_dict['treat_dc_field_phi']= [90-element for element in info['Hdc inc [deg]']] # These need to be checked by the IRM  
            temp_dict['treat_dc_field_theta']= [90-element for element in info['Hdc inc [deg]']] # These need to be checked by the IRM
            temp_dict['description']='Description='
            temp_dict['treat_step_num']=info['measlist']
            #,+info['Description']
            #+'date='+info['date']+', time='+info['time']+', series='+info['series']+', position[cm]='+info['position[cm]']+', Drift_ratio='+info['Drift_ratio']+' run#='+info['run#']+', Mode=', info['Mode']+', Type=',+info['Type']
            temp_dict['treat_temp']= info['Meas_T [K]']
            num_rows=len(temp_dict.index)
            temp_dict['sequence']= range(sequence,sequence+num_rows)
            temp_dict['quality']='g'
            temp_dict['standard']= 'u'
            temp_dict['method_codes']='place method codes here'
#            temp_dict['instrument_codes']= ""  # Could get this from measurement history table
            temp_dict['citations']= citation
            sequence=sequence+num_rows+1
            meas_info=pd.DataFrame(data=temp_dict)
            file=open(meas_file + '_remanence.txt',"w")
            file.write("tab\tmeasurements\n")
            file.close()
            meas_info.to_csv(meas_file + '_remanence.txt',sep='\t',index=False,mode='a')
            meas_file_list= meas_file_list + meas_file + '_remanence.txt ' 
            
        if "MPMSdc measurements" in sheet_name:
            print("Sheet Name:", sheet_name)

            # create magic table header
            file_sheet_name=sheet_name.replace(' ','_')
            file=open(meas_file + '_' + file_sheet_name + '.txt',"w")
            file.write("tab\tmeasurements\n")
            file.close()

            meas_file_list= meas_file_list + meas_file + "_" + file_sheet_name +".txt "  

            info=pd.DataFrame()
            temp_dict=pd.DataFrame()
            info = f.parse(sheet_name=sheet_name)
            columns=info.columns
            
            if MPMSdc_type == '1':  # needed for different IRM file formats. Format 1 is from Courtny Sprain's data
                speci_name=columns[1]
                T_name="specimen"
                Bapp_name=speci_name
                M_name='Unnamed: 2'
                reg_fit='Unnamed: 3'
                timestamp_name='Unnamed: 4'
                info.drop([0,1,2,3,4],inplace=True) # remove rows before data
            else: # this format is the default and the current IRM download 2021-07-07. From Leonard Ohenhen
                speci_name=columns[0]
                T_name=speci_name
                Bapp_name=speci_name+".1"
                M_name=speci_name+".2"
                reg_fit=speci_name+".3"
                timestamp_name=speci_name+".4"
                info.drop([0,1,2,3],inplace=True) # remove rows before data

            temp_dict['meas_temp']= info[T_name]  
            temp_dict['meas_field_dc']= info[Bapp_name]  
            temp_dict['magn_mass']= info[M_name]
            temp_dict['description']="reg fit=" + info[reg_fit].astype({reg_fit: str})
            temp_dict['timestamp']= info[timestamp_name]  
            num_rows=len(temp_dict.index)
            meas_num=[]
            for i in range(1,num_rows+1):
                meas_num.append(str(i))
            temp_dict['meas_num']=meas_num
            temp_dict['sequence']= range(sequence,sequence+num_rows)
            temp_dict['measurement']= speci_name + "_MPMSdc" + temp_dict['meas_num'] 
            temp_dict['experiment']=  speci_name + "_MPMSdc" 
            temp_dict['specimen']= speci_name
            temp_dict['quality']='g'
            temp_dict['standard']= 'u'
            temp_dict['method_codes']='LP-MRT'
#            temp_dict['instrument_codes']= ""  # Could get this from measurement history table
            temp_dict['citations']= citation
            temp_dict.dropna(inplace=True)
            sequence=sequence+num_rows+1
            temp_dict['treat_step_num']=temp_dict['meas_num']
#            temp_dict.drop(columns=['meas_num'], inplace=True)
            temp_dict.to_csv(meas_file + "_" + file_sheet_name + ".txt",sep='\t',index=False,mode='a')

            if MPMSdc_type == '1':  # needed for different IRM file formats. Format 1 is from Courtny Sprain data
                for column_num in range(6,len(columns)-1,6):
                    speci_name=columns[column_num+1]
                    T_name="specimen." + str(int(column_num/6))
                    Bapp_name=speci_name
                    M_name='Unnamed: ' + str(int(column_num+2))
                    reg_fit='Unnamed: ' + str(int(column_num+3))
                    timestamp_name='Unnamed: ' + str(int(column_num+4))

                    temp_dict['meas_temp']= info[T_name]
                    temp_dict['meas_field_dc']= info[Bapp_name]
                    temp_dict['magn_mass']= info[M_name]
                    temp_dict['description']="reg fit=" + info[reg_fit].astype({reg_fit: str})
                    temp_dict['timestamp']= info[timestamp_name]
                    num_rows=len(temp_dict.index)
                    meas_num=[]
                    for i in range(1,num_rows+1):
                        meas_num.append(str(i))
                    temp_dict["meas_num"]=meas_num
                    temp_dict['sequence']= range(sequence,sequence+num_rows)
                    temp_dict['measurement']= speci_name + "_MPMSdc" + temp_dict['meas_num']
                    temp_dict['experiment']=  speci_name + "_MPMSdc"
                    temp_dict['specimen']= speci_name
                    temp_dict['quality']='g'
                    temp_dict['standard']= 'u'
                    temp_dict['method_codes']='LP-MRT'
#                    temp_dict['instrument_codes']= ""  # Could get this from measurement history table
                    temp_dict['citations']= citation
                    temp_dict.dropna(inplace=True)
                    sequence=sequence+num_rows+1
                    temp_dict['treat_step_num']=temp_dict['meas_num']
                    meas_info=pd.DataFrame(data=temp_dict)
                    meas_info.to_csv(meas_file + "_" + file_sheet_name + ".txt",sep='\t',index=False,mode='a',header=False)

            else: # this format is the default and the current IRM download 2021-07-07. From Leonard Ohenhen
                column_num=0
                prev_speci_name=speci_name
                speci_name_num=0
                while column_num < len(columns):
                    speci_name=columns[column_num]
                    if "Unnamed" in speci_name: # skip extra blank column between specimen names
                        column_num+=1
                        speci_name=columns[column_num]
                    split=speci_name.split(".")
                    speci_name=split[0]
                    if speci_name != prev_speci_name:
                        speci_name_num=0
                    if speci_name_num == 0:
                        T_name=speci_name
                    else:
                        T_name=speci_name+"."+str(speci_name_num*5)
                    Bapp_name=speci_name+"."+str(speci_name_num*5+1)
                    M_name=speci_name+"."+str(speci_name_num*5+2)
                    reg_fit=speci_name+"."+str(speci_name_num*5+3)
                    timestamp_name=speci_name+"."+str(speci_name_num*5+4)
                    speci_name_num += 1
                    column_num += 6

                    temp_dict['meas_temp']= info[T_name]
                    temp_dict['meas_field_dc']= info[Bapp_name]
                    temp_dict['magn_mass']= info[M_name]
                    temp_dict['description']="reg fit=" + info[reg_fit].astype({reg_fit: str})
                    temp_dict['timestamp']= info[timestamp_name]
                    num_rows=len(temp_dict.index)
                    meas_num=[]
                    for i in range(1,num_rows+1):
                        meas_num.append(str(i))
                    temp_dict["meas_num"]=meas_num
                    temp_dict['sequence']= range(sequence,sequence+num_rows)
                    temp_dict['measurement']= speci_name + "_MPMSdc" + temp_dict['meas_num']
                    temp_dict['experiment']=  speci_name + "_MPMSdc"
                    temp_dict['specimen']= speci_name
                    temp_dict['quality']='g'
                    temp_dict['standard']= 'u'
                    temp_dict['method_codes']='LP-MRT'
#                    temp_dict['instrument_codes']= ""  # Could get this from measurement history table
                    temp_dict['citations']= citation
                    temp_dict.dropna(inplace=True)
                    sequence=sequence+num_rows+1
                    temp_dict['treat_step_num']=temp_dict['meas_num']
                    meas_info=pd.DataFrame(data=temp_dict)
                    meas_info.to_csv(meas_file + "_" + file_sheet_name + ".txt",sep='\t',index=False,mode='a',header=False)


    #combine specimen and measurement tables
    # do this at the end - may not be needed           dfSpec.fillna('', inplace=True) # replace "NaN"s with blanks 
    print("speci_file_list=",speci_file_list)
    os.system("combine_magic.py -F specimens.txt -f " + speci_file_list)
    print("meas_file_list=",meas_file_list)
    os.system("combine_magic.py -F measurements.txt -f " + meas_file_list)
    print("end")
    return(True, meas_file)


### Ikayaki (Helsinki CSV, GTK DAT) conversion

def _ikayaki_number(text):
    """A number from a field of an Ikayaki or GTK file; None for an empty field or 'null'."""
    text = str(text).strip()
    if text in ('', 'null', 'NaN'):
        return None
    return float(text)


def _ikayaki_read_csv(path):
    """
    Read a Helsinki (Ikayaki) CSV export: one specimen, semicolon-delimited.

    Returns
    ---------
    head : dict of the header fields (label without the colon -> value)
    steps : list of dicts with 'value' (the step, mT or degrees C), 'sample'
        (X, Y, Z in sample coordinates, Am2) and 'geo' (dec, inc in geographic
        coordinates, from X', Y', Z' in Am2)
    step_label : the heading of the step column (e.g. 'AF (mT)')
    """
    # Ikayaki writes ISO-8859-1 (the degree and superscript-two signs); a copy
    # saved again as UTF-8 is read as UTF-8
    with open(path, 'rb') as f:
        raw = f.read()
    try:
        text = raw.decode('utf-8')
    except UnicodeDecodeError:
        text = raw.decode('latin-1')
    lines = text.lstrip('﻿').splitlines()
    head, steps, columns = {}, [], None
    for line in lines:
        fields = line.split(';')
        if columns is None:
            if fields[0].strip() == '#':
                columns = [c.strip() for c in fields]
                continue
            # header lines: "Label:;value;;Label:;value ..."
            for k, field in enumerate(fields[:-1]):
                if field.strip().endswith(':'):
                    head[field.strip()[:-1].strip()] = fields[k + 1].strip()
            continue
        if not line.strip():
            continue
        steps.append(fields)
    if columns is None:
        raise ValueError('{}: no measurement table (a line starting "#;")'.format(os.path.split(path)[1]))
    # the moments in Am2: M, then X', Y', Z' (geographic), then X, Y, Z (sample coordinates)
    moment_col = [k for k, c in enumerate(columns) if c.startswith('M (Am')]
    if not moment_col:
        raise ValueError('{}: no "M (Am2)" column; only Ikayaki CSV files with moments in Am2 '
                         'are read'.format(os.path.split(path)[1]))
    m = moment_col[0]
    rows = []
    for fields in steps:
        if len(fields) < m + 7:
            raise ValueError('{}: row {!r} has {} fields, fewer than the {} of the table heading'.format(
                os.path.split(path)[1], ';'.join(fields)[:40], len(fields), m + 7))
        value = _ikayaki_number(fields[1])
        sample = [_ikayaki_number(v) for v in fields[m + 4:m + 7]]
        geo = [_ikayaki_number(v) for v in fields[m + 1:m + 4]]
        if value is None or None in sample:
            raise ValueError('{}: row {} could not be read'.format(os.path.split(path)[1], fields[0]))
        rows.append({'value': value, 'sample': sample,
                     'geo': pmag.cart2dir(geo)[:2] if None not in geo and any(geo) else None})
    return head, rows, columns[1]


def _ikayaki_read_dat(path):
    """
    Read a GTK DAT file (the fixed-width layout of the Geological Survey of
    Finland's magnetometer program, which Ikayaki also writes): one specimen.

    Returns
    ---------
    head : dict of the header fields (Name, Rocktype, Site, Sampletype, Comment,
        Lat, Lon, Str, Dip, Bstr, Bdip, Vol, Mass) and 'program' (first line)
    steps : list of dicts with 'value' (the step as written), 'sample' (Xkomp,
        Ykomp, Zkomp as written) and 'geo' (Dec, Inc)
    step_type : 'AF' or 'TH', from the heading of the step column
    """
    file_name = os.path.split(path)[1]
    with open(path, encoding='latin-1') as f:
        lines = f.read().splitlines()
    head = {'program': lines[0][5:].strip() if lines else ''}
    k = 1
    while k < len(lines) and ':' in lines[k]:
        key, _, value = lines[k].partition(':')
        head[key.strip()] = value.strip()
        k += 1
    if k + 2 >= len(lines) or not lines[k].split() or lines[k].split()[0] != 'Lat':
        raise ValueError('{}: no "Lat Lon Str Dip Bstr Bdip Vol Mass" header'.format(file_name))
    for key, value in zip(lines[k].split(), lines[k + 1].split()):
        head[key] = _ikayaki_number(value)
    step_type = lines[k + 2][:2].upper()
    if step_type not in ('AF', 'TH'):
        raise ValueError('{}: the step column is headed {!r}, not AF or TH'.format(file_name, lines[k + 2][:2]))
    rows = []
    for line in lines[k + 3:]:
        if not line.strip():
            continue
        # fixed widths: step 4, Dec 8, Inc 7, Int 11, Sus 9, T63 7, Xkomp, Ykomp, Zkomp 11
        try:
            value = float(line[0:4])
            dec, inc = float(line[4:12]), float(line[12:19])
            sample = [float(line[46:57]), float(line[57:68]), float(line[68:79])]
        except ValueError:
            parts = line.split()
            try:
                value, dec, inc = float(parts[0]), float(parts[1]), float(parts[2])
                sample = [float(v) for v in parts[6:9]]
            except (ValueError, IndexError):
                raise ValueError('{}: line {!r} could not be read'.format(file_name, line))
        rows.append({'value': value, 'sample': sample, 'geo': [dec, inc]})
    return head, rows, step_type


def ikayaki(mag_file="", dir_path=".", input_dir_path="",
            meas_file="measurements.txt", spec_file="specimens.txt",
            samp_file="samples.txt", site_file="sites.txt", loc_file="locations.txt",
            specnum=0, samp_con='1', location="unknown", lat="", lon="",
            noave=True, meth_code="", instrument="", user="", tolerance=0.5):
    """
    Convert Ikayaki files (University of Helsinki) and GTK DAT files
    (Geological Survey of Finland) to MagIC format files.

    Ikayaki is the program that runs the 2G magnetometer of the Solid Earth
    Geophysics Laboratory in Helsinki (source: github.com/luontola/ikayaki).
    It exports a project (one specimen) as a semicolon-delimited CSV file; the
    DAT layout is that of the program of the Geological Survey of Finland
    (GTK), which Ikayaki can also write. Both kinds of file are recognised
    from their content.

    Parameters
    ----------
    mag_file : str or list of str
        input file name, or a list of file names; default "" converts every
        .csv and .dat file in input_dir_path
    dir_path : str
        working directory, default "."
    input_dir_path : str
        input file directory IF different from dir_path, default ""
    meas_file : str
        output measurement file name, default "measurements.txt"
    spec_file : str
        output specimen file name, default "specimens.txt"
    samp_file: str
        output sample file name, default "samples.txt"
    site_file : str
        output site file name, default "sites.txt"
    loc_file : str
        output location file name, default "locations.txt"
    specnum : int
        number of characters to designate a specimen, default 0
    samp_con : str
        sample/site naming convention, default '1', see info below; a site
        name in the file takes precedence
    location : str
        location name, default "unknown"
    lat : float or str
        latitude, used for sites whose file gives none, default ""
    lon : float or str
        longitude, used for sites whose file gives none, default ""
    noave : bool
        do not average repeated measurements of a step, default True
    meth_code : str
        colon-delimited sample orientation method codes, default "" (written as SO-NO)
    instrument : str
        instrument code for the measurements, default ""
    user : str
        analyst, default ""
    tolerance : float
        largest angle in degrees allowed between the geographic directions
        stored in a file and those calculated from the converted orientation,
        default 0.5

    Returns
    ---------
    Tuple : (True or False indicating if conversion was successful, file name written)

    Info
    --------
    Helsinki CSV:
        The header gives the specimen, area and site, latitude and longitude,
        the sample type (core or hand), the strike and dip of the sample, its
        mass (g) and volume (cm3), and the project type (AF, Thermal or
        Thellier). The table gives, for every step, the moment in Am2 in
        geographic (X', Y', Z') and sample (X, Y, Z) coordinates, beside the
        same components normalized by volume (mA/m) or mass (mAm2/kg); the
        Am2 columns are used. Thellier projects are not converted. The step
        column is in mT (heading "AF (mT)") or degrees C. Ikayaki has no
        bedding.
    GTK DAT:
        A header (Name, Rocktype, Site, Sampletype, Comment), a line with Lat,
        Lon, Str, Dip, Bstr, Bdip, Vol (cm3) and Mass (g), then a fixed-width
        table: step, geographic Dec and Inc, intensity, susceptibility, T63
        and the Xkomp, Ykomp, Zkomp components in sample coordinates. In a
        file written by the GTK program the components are in mA/m (Satu
        Mertanen, through Paleomagnetism.org); in a file written by Ikayaki
        (first line "SQUID Ikayaki ...") they are in Am2, written with four
        decimals (Project.exportToDAT), so that most moments are 0.0000: a
        step whose components are all zero stops the conversion, and a
        coarse one fails the orientation check; convert Ikayaki's CSV export
        instead. Ikayaki also writes no volume or mass in the DAT file. AF
        steps (column heading AF) are written in tenths of a mT, as Ikayaki
        writes them (1600 is 160 mT); this is not documented for the GTK
        program and a warning is printed. TH steps are in degrees C. Bedding (Bstr, Bdip) is
        read as strike and dip with the right-hand rule (dip direction =
        strike + 90); this is not documented and no file with bedding has been
        checked, so a warning is printed when the bedding dip is not 0.

    Intensities:
        magn_moment (Am2) is written where the moment is known (CSV; GTK DAT
        with a volume), with magn_volume (A/m) when the volume is given and
        magn_mass (Am2/kg) when the mass is; a GTK DAT file without a volume
        gives magn_volume only.

    Orientation:
        Ikayaki's transformation from sample to geographic coordinates
        (Project.updateTransforms) is reproduced in the MagIC convention
        (azimuth and dip of the specimen X axis, dip positive down, Y axis
        horizontal):
            core sample: the strike is the azimuth of the core and the dip
                (0 to 180) its dip, the X axis is in the vertical plane of the
                core axis: azimuth = strike, dip = dip - 90
            hand sample: the X axis lies along the strike of the oriented
                face and the Y axis down its dip, so the Y axis is not
                horizontal; the specimen axes are turned about Z
                (x = -Y, y = X) and azimuth = strike - 90, dip = -dip
        The geographic directions in each file are calculated again from
        the converted specimen directions and orientation (pmag.dogeo); a file
        whose directions differ by more than tolerance is not converted. The
        GTK core-sample branch has not been checked on a GTK file; the check
        will stop the conversion if it does not hold.

    Sample naming convention:
        [1] XXXXY: where XXXX is an arbitrary length site designation and Y
            is the single character sample designation.  e.g., TG001a is the
            first sample from site TG001.    [default]
        [2] XXXX-YY: YY sample from site XXXX (XXX, YY of arbitary length)
        [3] XXXX.YY: YY sample from site XXXX (XXX, YY of arbitary length)
        [4-Z] XXXX[YYY]:  YYY is sample designation with Z characters from site XXX
        [5] site name = sample name
        [6] site name entered in site_name column in the orient.txt format input file  -- NOT CURRENTLY SUPPORTED
        [7-Z] [XXX]YYY:  XXX is site designation with Z characters from samples  XXXYYY
    """
    input_dir_path, output_dir_path = pmag.fix_directories(input_dir_path, dir_path)
    specnum = - int(specnum)
    samp_con = str(samp_con)
    version_num = pmag.get_version()
    samp_con, Z, message = pmag.parse_samp_con(samp_con)
    if message:
        print(message)
        return False, message

    # input files
    if isinstance(mag_file, (list, tuple)):
        mag_files = [pmag.resolve_file_name(f, input_dir_path) for f in mag_file]
    elif mag_file:
        mag_files = [pmag.resolve_file_name(mag_file, input_dir_path)]
    elif os.path.isdir(input_dir_path):
        mag_files = sorted(os.path.join(input_dir_path, f) for f in os.listdir(input_dir_path)
                           if f.lower().endswith(('.csv', '.dat')))
    else:
        mag_files = []
    if not mag_files:
        print('no Ikayaki or GTK files found in', input_dir_path)
        return False, 'no Ikayaki or GTK files found'

    meas_file = pmag.resolve_file_name(meas_file, output_dir_path)
    spec_file = pmag.resolve_file_name(spec_file, output_dir_path)
    samp_file = pmag.resolve_file_name(samp_file, output_dir_path)
    site_file = pmag.resolve_file_name(site_file, output_dir_path)
    loc_file = pmag.resolve_file_name(loc_file, output_dir_path)

    SpecRecs, SampRecs, SiteRecs, MeasRecs = [], [], [], []
    sample_names, site_names, specimen_names = [], [], []
    for path in mag_files:
        file_name = os.path.split(path)[1]
        try:
            with open(path, encoding='latin-1') as f:
                first = f.readline()
            if ';' in first:
                head, rows, step_label = _ikayaki_read_csv(path)
                kind = 'csv'
            else:
                head, rows, step_label = _ikayaki_read_dat(path)
                kind = 'dat'
        except (IOError, ValueError) as ex:
            print(ex)
            return False, str(ex)
        if not rows:
            print('-W- {} has no measurements, skipped'.format(file_name))
            continue

        # what the file says of the specimen, its orientation and the steps
        if kind == 'csv':
            specimen = head.get('Specimen', '') or os.path.splitext(file_name)[0]
            sample_type = head.get('Sample type', '').lower()
            strike, sample_dip = _ikayaki_number(head.get('Strike', '')), _ikayaki_number(head.get('Dip', ''))
            volume, mass = _ikayaki_number(head.get('Volume [cm^3]', '')), _ikayaki_number(head.get('Mass [g]', ''))
            file_site = head.get('Site', '')
            file_lat, file_lon = _ikayaki_number(head.get('Latitude', '')), _ikayaki_number(head.get('Longitude', ''))
            project = head.get('Project type', '')
            label = step_label.lower()
            if 'af' in label or 'mt' in label:
                step_type = 'A'
            elif 'c)' in label or label.startswith(('t', 'temp')):
                step_type = 'T'
            else:
                step_type = {'af': 'A', 'thermal': 'T'}.get(project.lower(), '')
            if project.lower() == 'thellier':
                message = '{}: Thellier projects are not converted (the lab field steps are not in the file)'.format(
                    file_name)
                print(message)
                return False, message
            if not step_type:
                message = '{}: the step column ({}) and project type ({}) do not say whether the steps are AF ' \
                          'or thermal'.format(file_name, step_label, project)
                print(message)
                return False, message
            af_scale = 1.
            components = [row['sample'] for row in rows]                 # Am2
            normalized = None
            bed_strike, bed_dip = None, None
            rock = head.get('Rock type', '')
        else:
            specimen = head.get('Name', '') or os.path.splitext(file_name)[0]
            sample_type = head.get('Sampletype', '').lower()
            strike, sample_dip = head.get('Str'), head.get('Dip')
            volume, mass = head.get('Vol'), head.get('Mass')
            file_site = head.get('Site', '')
            file_lat, file_lon = head.get('Lat'), head.get('Lon')
            step_type = 'A' if step_label == 'AF' else 'T'
            af_scale = 0.1
            if step_type == 'A':
                print('-W- {}: AF steps read as tenths of a mT, as Ikayaki writes them ({:g} is {:g} mT)'.format(
                    file_name, rows[-1]['value'], rows[-1]['value'] * af_scale))
            if 'ikayaki' in head['program'].lower():
                components = [row['sample'] for row in rows]             # Am2
                normalized = None
            else:
                # mA/m: the magnetization is written; the moment needs the volume
                normalized = [[1e-3 * v for v in row['sample']] for row in rows]
                if volume:
                    components = [[v * volume * 1e-6 for v in vec] for vec in normalized]
                else:
                    components = None
                    print('-W- {}: no volume in the file, so the magnetizations (A/m) are written '
                          'without moments'.format(file_name))
            bed_strike, bed_dip = head.get('Bstr'), head.get('Bdip')
            rock = head.get('Rocktype', '')
        # Ikayaki writes 0 (CSV) or a negative number (DAT) when no volume or mass was entered
        volume = volume if volume is not None and volume > 0 else None
        mass = mass if mass is not None and mass > 0 else None
        empty = [k + 1 for k, row in enumerate(rows) if not any(row['sample'])]
        if empty:
            # Ikayaki writes the DAT components in Am2 with four decimals, so most moments become 0.0000
            message = ('{}: the components of step(s) {} are all zero; a DAT file written by Ikayaki keeps '
                       'four decimals of the moment in Am2 - convert the CSV export instead').format(
                           file_name, ', '.join(str(k) for k in empty))
            print(message)
            return False, message
        if specimen in specimen_names:
            message = '{}: specimen {} is in another file too'.format(file_name, specimen)
            print(message)
            return False, message
        specimen_names.append(specimen)
        if sample_type.startswith('core'):
            sample_type = 'core'
        elif sample_type.startswith('hand'):
            sample_type = 'hand'
        else:
            message = '{}: sample type {!r} is neither core nor hand'.format(file_name, sample_type)
            print(message)
            return False, message
        if kind == 'dat' and sample_type == 'core':
            print('-W- {}: a GTK core sample is oriented as Ikayaki orients a core; this has not been '
                  'checked on a GTK file before (the geographic directions in the file are)'.format(file_name))

        # the specimen axes and orientation in the MagIC convention
        vectors = components if components is not None else normalized
        if sample_type == 'core':
            spec_vectors = [list(v) for v in vectors]
            azimuth, dip = None, None
            if strike is not None and sample_dip is not None:
                azimuth, dip = strike % 360., sample_dip - 90.
            axes_note = ''
        else:
            spec_vectors = [[-v[1], v[0], v[2]] for v in vectors]
            azimuth, dip = None, None
            if strike is not None and sample_dip is not None:
                azimuth, dip = (strike - 90.) % 360., -sample_dip
            axes_note = ('hand sample: specimen x = -Y, y = X of the Ikayaki sample axes (X along the strike of '
                         'the oriented face, Y down its dip), so that y is horizontal')
        directions = [pmag.cart2dir(v) for v in spec_vectors]

        # check the orientation against the geographic directions in the file
        if azimuth is None:
            print('-W- {}: no strike and dip in the file, so the sample is written without its '
                  'orientation'.format(file_name))
        else:
            pairs = [(pmag.dogeo(d[0], d[1], azimuth, dip), row['geo'])
                     for d, row in zip(directions, rows) if row['geo'] is not None and d[2] > 0]
            if pairs:
                misfit = np.max(pmag.angle(np.array([p[0] for p in pairs]), np.array([p[1] for p in pairs])))
                if misfit > tolerance:
                    message = ('{}: geographic directions calculated from the sample orientation differ from '
                               'those in the file by up to {:.1f} degrees ({} sample, strike {}, dip {})').format(
                                   file_name, misfit, sample_type, strike, sample_dip)
                    print(message)
                    return False, message

        # names
        sample = specimen[:specnum] if specnum != 0 else specimen
        site = file_site or pmag.parse_site(sample, samp_con, Z)

        bed_dip_direction = None
        if bed_dip:
            bed_dip_direction = (bed_strike + 90.) % 360.
            print('-W- {}: bedding read as strike {} and dip {} (right-hand rule: dip direction {}); not '
                  'checked against tilt-corrected directions, which the file does not give'.format(
                      file_name, bed_strike, bed_dip, bed_dip_direction))

        # measurements
        rows_out = []
        for k, (row, d) in enumerate(zip(rows, directions)):
            MeasRec = {'specimen': specimen, 'citations': 'This study', 'software_packages': version_num,
                       'treat_temp': '%8.3e' % (273), 'meas_temp': '%8.3e' % (273), 'treat_ac_field': '0',
                       'quality': 'g', 'standard': 'u'}
            value = row['value']
            if k == 0 and value == 0:
                meas_type = 'LT-NO'
            elif step_type == 'A':
                meas_type = 'LT-AF-Z'
                MeasRec['treat_ac_field'] = '%8.3e' % (value * af_scale * 1e-3)   # mT -> tesla
            else:
                meas_type = 'LT-T-Z'
                MeasRec['treat_temp'] = '%8.3e' % (value + 273.)                   # C -> kelvin
            MeasRec['method_codes'] = meas_type
            MeasRec['dir_dec'] = '%7.1f' % (d[0])
            MeasRec['dir_inc'] = '%7.1f' % (d[1])
            MeasRec['vector'] = spec_vectors[k]             # intensities are written from it below
            if instrument:
                MeasRec['instrument_codes'] = instrument
            if user:
                MeasRec['analysts'] = user
            rows_out.append(MeasRec)
        if not noave:
            averaged = []
            for MeasRec in rows_out:
                last = averaged[-1] if averaged else None
                key = (MeasRec['method_codes'], MeasRec['treat_temp'], MeasRec['treat_ac_field'])
                if last is not None and (last[0]['method_codes'], last[0]['treat_temp'],
                                         last[0]['treat_ac_field']) == key:
                    last.append(MeasRec)
                else:
                    averaged.append([MeasRec])
            rows_out = []
            for group in averaged:
                rec = dict(group[-1])
                if len(group) > 1:
                    mean = np.mean([g['vector'] for g in group], axis=0)
                    d = pmag.cart2dir(mean)
                    rec['dir_dec'], rec['dir_inc'] = '%7.1f' % (d[0]), '%7.1f' % (d[1])
                    rec['vector'] = list(mean)
                    rec['dir_csd'] = '%7.1f' % (pmag.fisher_mean([pmag.cart2dir(g['vector'])[:2] for g in group])['csd'])
                    rec['description'] = 'average of {} measurements'.format(len(group))
                    rec['averaged'] = True
                rows_out.append(rec)
        types = [rec['method_codes'] for rec in rows_out]
        protocols = [code for meas_type, code in (('LT-T-Z', 'LP-DIR-T'), ('LT-AF-Z', 'LP-DIR-AF'))
                     if meas_type in types] or ['LP-NO']
        experiment = specimen + '_' + '_'.join(protocols)
        for k, MeasRec in enumerate(rows_out):
            # the moment (Am2), and the magnetization by volume (A/m) and by mass (Am2/kg) where known
            intensity = pmag.cart2dir(MeasRec.pop('vector'))[2]
            if components is not None:
                MeasRec['magn_moment'] = '%10.4e' % (intensity)
                if volume:
                    MeasRec['magn_volume'] = '%10.4e' % (intensity / (volume * 1e-6))
                if mass:
                    MeasRec['magn_mass'] = '%10.4e' % (intensity / (mass * 1e-3))
            else:
                MeasRec['magn_volume'] = '%10.4e' % (intensity)
            MeasRec['method_codes'] = ':'.join([MeasRec['method_codes']] + protocols + (
                ['DE-VM'] if MeasRec.pop('averaged', False) else []))
            MeasRec['experiment'] = experiment
            MeasRec['measurement'] = '{}-{}'.format(experiment, k + 1)
            MeasRec['treat_step_num'] = str(k + 1)
            MeasRec['sequence'] = str(len(MeasRecs) + 1)
            MeasRecs.append(MeasRec)

        SpecRec = {'specimen': specimen, 'sample': sample, 'citations': 'This study',
                   'experiments': experiment, 'method_codes': ':'.join(protocols)}
        if volume:
            SpecRec['volume'] = '%10.4e' % (volume * 1e-6)                        # cm3 -> m3
        if mass:
            SpecRec['weight'] = '%10.4e' % (mass * 1e-3)                          # g -> kg
        if axes_note:
            SpecRec['description'] = axes_note
        if user:
            SpecRec['analysts'] = user
        SpecRecs.append(SpecRec)

        if sample not in sample_names:
            sample_names.append(sample)
            SampRec = {'sample': sample, 'site': site, 'citations': 'This study',
                       'method_codes': meth_code if meth_code else 'SO-NO'}
            if azimuth is not None:
                SampRec['azimuth'] = '%7.1f' % (azimuth)
                SampRec['dip'] = '%7.1f' % (dip)
            if bed_dip_direction is not None:
                SampRec['bed_dip_direction'] = '%7.1f' % (bed_dip_direction)
                SampRec['bed_dip'] = '%7.1f' % (bed_dip)
            if rock:
                SampRec['description'] = 'rock type in the file: {}'.format(rock)
            if user:
                SampRec['analysts'] = user
            SampRecs.append(SampRec)
        if site not in site_names:
            site_names.append(site)
            SiteRec = {'site': site, 'location': location, 'citations': 'This study', 'lat': lat, 'lon': lon}
            # 0, 0 is what Ikayaki writes when no position was entered
            if file_lat is not None and file_lon is not None and (file_lat, file_lon) != (0., 0.):
                SiteRec['lat'], SiteRec['lon'] = file_lat, file_lon
            SiteRecs.append(SiteRec)

    if not MeasRecs:
        print('no measurements found in the Ikayaki or GTK files')
        return False, 'no measurements found in the Ikayaki or GTK files'

    LocRec = {'location': location, 'citations': 'This study'}
    site_lats = [float(rec['lat']) for rec in SiteRecs if str(rec['lat']).strip() != ""]
    site_lons = [float(rec['lon']) for rec in SiteRecs if str(rec['lon']).strip() != ""]
    if site_lats and site_lons:
        LocRec['lat_n'], LocRec['lat_s'] = max(site_lats), min(site_lats)
        LocRec['lon_e'], LocRec['lon_w'] = max(site_lons), min(site_lons)

    con = cb.Contribution(output_dir_path, read_tables=[])
    _fill_required_codes(SpecRecs, SampRecs, MeasRecs)
    con.add_magic_table_from_data(dtype='specimens', data=SpecRecs)
    con.add_magic_table_from_data(dtype='samples', data=SampRecs)
    con.add_magic_table_from_data(dtype='sites', data=SiteRecs)
    con.add_magic_table_from_data(dtype='locations', data=[LocRec])
    con.add_magic_table_from_data(dtype='measurements', data=MeasRecs)
    con.tables['specimens'].write_magic_file(custom_name=spec_file, dir_path=dir_path)
    con.tables['samples'].write_magic_file(custom_name=samp_file, dir_path=dir_path)
    con.tables['sites'].write_magic_file(custom_name=site_file, dir_path=dir_path)
    con.tables['locations'].write_magic_file(custom_name=loc_file, dir_path=dir_path)
    con.tables['measurements'].write_magic_file(custom_name=meas_file, dir_path=dir_path)
    return True, meas_file


### JR6_jr6_magic conversion

def _agico_orientation(azimuth, dip, P2, P3):
    """
    Azimuth and dip of the 12 o'clock line of the frontal side of a core from
    the angles entered in AGICO software and the orientation parameters
    (Remasoft manual, "Orientation parameters").

    Parameters
    ----------
    azimuth : float
        azimuth of the direction at P3 o'clock
    dip : float
        dip of the frontal side (P2 = 0) or plunge of the core axis (P2 = 90)
    P2 : int
        0 or 90
    P3 : int
        12, 3, 6 or 9

    Returns
    -------
    tuple : (azimuth, dip) in the MagIC convention
    """
    azimuth = (azimuth + 30. * (12 - P3)) % 360.
    if P2 == 90:
        dip = dip - 90.
    else:
        dip = -dip
    return azimuth, dip


def _jr6_orientation(specimen, angles, bedding, params):
    """
    Orientation of a measurement in a .jr6 file or a REMA6 printout, for
    jr6_jr6 and jr6_txt (see the docstring of jr6_jr6).

    Parameters
    ----------
    specimen : str
        specimen name, for the messages
    angles : (float, float)
        the sample azimuth and dip as entered
    bedding : (float, float)
        azimuth and dip of the first foliation as entered
    params : (int, int, int, int)
        orientation parameters P1-P4

    Returns
    -------
    tuple : ((azimuth, dip, bed_dip_direction, bed_dip), dec_rotation, message)
        dec_rotation takes declinations from the fiducial mark to the 12
        o'clock line; the bedding is blank if its dip is 0; message is empty
        unless the parameters are not supported
    """
    P1, P2, P3, P4 = params
    if P1 not in (12, 3, 6, 9) or P3 not in (12, 3, 6, 9) or P2 not in (0, 90):
        return None, None, '{}: orientation parameters P1-P3 = {} {} {} are not supported'.format(
            specimen, P1, P2, P3)
    azimuth, dip = _agico_orientation(angles[0], angles[1], P2, P3)
    # bedding: P4 = 0 if the first foliation field is the dip direction, 90 if it
    # is the strike (right-hand rule); a dip of 0 is no bedding, as in REMA6 and Remasoft
    bed_dip_direction, bed_dip = "", ""
    if bedding[1] != 0:
        if P4 not in (0, 90):
            return None, None, '{}: orientation parameter P4 = {} is not supported'.format(specimen, P4)
        bed_dip_direction, bed_dip = (bedding[0] + P4) % 360., bedding[1]
    return (azimuth, dip, bed_dip_direction, bed_dip), 30. * (P1 % 12), ''


def _jr6_treatment(label, meth_code):
    """
    Treatment of a JR6 step label: NRM or 0; A10, AD10 or 10 mT; T100, TD100
    or 100 C; a number alone if meth_code is LP-DIR-AF or LP-DIR-T.

    Returns
    -------
    tuple : ((lab treatment code, treat_temp in kelvin, treat_ac_field in tesla),
        message); message is empty unless the label is not one of these
    """
    if label in ('NRM', '0'):
        return ("LT-NO", '%8.3e' % (273), '0'), ''
    number = r'(\d+\.?\d*|\.\d+)'
    af = re.match(r'AD?\s*' + number + '$', label) or re.match(number + r'\s*mT$', label)
    thermal = re.match(r'TD?\s*(-?\d+\.?\d*)$', label) or re.match(r'(-?\d+\.?\d*)\s*\xb0?\s*C$', label)
    unlabelled = re.match(number + '$', label)
    if unlabelled and meth_code == 'LP-DIR-AF':
        af = unlabelled
    elif unlabelled and meth_code == 'LP-DIR-T':
        thermal = unlabelled
    if af:
        return ("LT-AF-Z", '%8.3e' % (273), '%8.3e' % (float(af.group(1))*1e-3)), ''  # mT to tesla
    if thermal:
        return ("LT-T-Z", '%8.3e' % (float(thermal.group(1))+273.), '0'), ''  # C to kelvin
    # need to add IRM, and ARM options
    return None, ('measurement type unknown: {}; the steps read are NRM, AF (A10, AD10, 10 mT) and thermal '
                  '(T100, TD100, 100 C), or numbers alone with meth_code LP-DIR-AF or LP-DIR-T').format(label)


def _jr6_read_line(line):
    """
    Values of a line of a .jr6 file.

    REMA6 writes fields of fixed width, with the numbers right-aligned: names
    and step labels can contain spaces, and full fields run together
    (-9.29-10.65). Lines in which a number does not end at the end of its field
    (edited files, other software) are read as separated by white space, where
    only a minus sign can start a number without a space before it, and the
    step label can end in a unit (20 C). Lines with tabs are split at the tabs.

    Parameters
    ----------
    line : str

    Returns
    -------
    list : specimen, step, the three components, exponent, azimuth, dip,
        foliation (2), lineation (2), P1-P4 and precision; None if the line
        cannot be read
    """
    widths = [10, 8, 6, 6, 6, 4, 4, 4, 4, 4, 4, 4, 3, 3, 3, 3, 4]
    data_types = [str] * 2 + [float] * 3 + [int] + [float] * 6 + [int] * 4 + [float]
    line = line.rstrip()
    readings = []
    if '\t' in line:
        readings.append(line.split('\t'))
    else:
        ends = np.cumsum(widths)
        fields = [line[end-width:end] for width, end in zip(widths, ends)]
        if all(field[-1:].strip() for field in fields[2:]):
            readings.append(fields)
        separated = re.match(r'\s*(\S+)\s+(\S+(?:\s+(?:\xb0?C|mT))?)\s+(-?[\d.]+)'
                             + r'(?:\s+|(?=-))(-?[\d.]+)' * 14 + r'\s*$', line)
        if separated:
            readings.append(separated.groups())
    for fields in readings:
        if len(fields) != len(widths):
            continue
        try:
            return [data_type(field.strip()) for data_type, field in zip(data_types, fields)]
        except ValueError:
            continue
    return None


def _jr6_sample_conflicts(conflicts):
    """
    The message for jr6_jr6 and jr6_txt when specimens of one sample have
    different orientations or bedding, so that no one sample orientation fits
    them.

    Parameters
    ----------
    conflicts : list of (specimen, first specimen of the sample, sample)

    Returns
    -------
    str
    """
    pairs = ', '.join('{} and {} (sample {})'.format(*conflict) for conflict in conflicts[:5])
    if len(conflicts) > 5:
        pairs += ' and {} more'.format(len(conflicts) - 5)
    return ('specimens of one sample have different orientations or bedding: {}; the sample orientation would be '
            'that of the first specimen only. Set specnum so that each sample is named '
            'correctly (specnum=0: every specimen is its own sample; check that the naming '
            'convention samp_con still gives the right sites)').format(pairs)


def jr6_jr6(mag_file, dir_path=".", input_dir_path="",
            meas_file="measurements.txt", spec_file="specimens.txt",
            samp_file="samples.txt", site_file="sites.txt", loc_file="locations.txt",
            specnum=1, samp_con='1', location='unknown', lat='', lon='',
            noave=False, meth_code="LP-NO", volume=12, JR=False, user=""):

    """
    Convert JR6 .jr6 files to MagIC file(s)

    Parameters
    ----------
    mag_file : str
        input file name
    dir_path : str
        working directory, default "."
    input_dir_path : str
        input file directory IF different from dir_path, default ""
    meas_file : str
        output measurement file name, default "measurements.txt"
    spec_file : str
        output specimen file name, default "specimens.txt"
    samp_file: str
        output sample file name, default "samples.txt"
    site_file : str
        output site file name, default "sites.txt"
    loc_file : str
        output location file name, default "locations.txt"
    specnum : int
        number of characters to designate a specimen, default 1
    samp_con : str
        sample/site naming convention, default '1', see info below
    location : str
        location name, default "unknown"
    lat : float
        latitude, default ""
    lon : float
        longitude, default ""
    noave : bool
       do not average duplicate measurements, default False (so by default, DO average)
    meth_code : str
        colon-delimited method codes to describe experiment
        default:  "LP-NO"
        if AF demag, meth_code='LP-DIR-AF'
        if thermal demag, meth_code='LP-DIR-T'
    volume : float
        volume in ccs, default 12
    JR : bool
        IODP samples measured on the JOIDES Resolution, in files with the
        three components written as -z, y, x instead of x, y, z, default
        False. The other fields are assumed to be the same, each sample is a
        site (samp_con='5') and FS-C-DRILL-IODP:SP-SS-C:SO-V is added to
        meth_code. This layout has not been checked against a file: the .jr6
        files of IODP Expedition 402 have x, y, z and are read without JR
    user : str
        user name, default ""

    Returns
    ---------
    Tuple : (True or False indicating if conversion was successful, meas_file name written)

    Info
    --------
    Sample naming convention:
        [1] XXXXY: where XXXX is an arbitrary length site designation and Y
            is the single character sample designation.  e.g., TG001a is the
            first sample from site TG001.    [default]
        [2] XXXX-YY: YY sample from site XXXX (XXX, YY of arbitrary length)
        [3] XXXX.YY: YY sample from site XXXX (XXX, YY of arbitrary length)
        [4-Z] XXXX[YYY]:  YYY is sample designation with Z characters from site XXX
        [5] site name same as sample
        [6] site is entered under a separate column -- NOT CURRENTLY SUPPORTED
        [7-Z] [XXXX]YYY:  XXXX is site designation with Z characters with sample name XXXXYYYY

    File:
        REMA6 writes fields of fixed width. Lines separated by tabs, and lines
        whose numbers do not end at the end of their fields, are read as
        separated by tabs or spaces. If a line cannot be read, the conversion
        stops and names it.
        The steps read are NRM, AF (A10, AD10, 10 mT) and thermal (T100, TD100,
        100 C), and numbers alone if meth_code is LP-DIR-AF or LP-DIR-T.

    Orientation:
        Each line gives the sample azimuth and dip, the bedding (foliation)
        and the AGICO orientation parameters P1-P4, which are read as in rs3:
        P3 and P2 give the azimuth and dip of the 12 o'clock line of the core,
        which are written as the sample azimuth and dip; for P1 other than 12
        the declinations in specimen coordinates are rotated by 30 * P1 so
        that they refer to that line (rs3 instead turns the azimuth and dip
        to the fiducial mark; the geographic directions are the same); P4 is 0 if
        the first bedding field is the dip direction, 90 if it is the strike
        (right-hand rule, dip direction = strike + 90). P1 and P3 must be 12,
        3, 6 or 9, P2 0 or 90, and so must P4 if there is bedding. A bedding
        dip of 0 is read as no bedding (REMA6 writes 0 0 when none was
        entered) and bed_dip_direction and bed_dip are left blank. The sample takes the
        orientation and bedding of its first line. If another specimen of the
        same sample (as named with specnum) starts with a different
        orientation or bedding, the conversion stops and names the specimens:
        set specnum so that they are different samples (specnum=0: each
        specimen is its own sample). If the orientation or bedding of one
        specimen changes between its lines, a warning is printed and the
        sample keeps the first.

    """

    version_num = pmag.get_version()
    input_dir_path, output_dir_path = pmag.fix_directories(input_dir_path, dir_path)
    if specnum:
        specnum = - int(specnum)
    else:
        specnum=0
    samp_con = str(samp_con)
    volume = float(volume) * 1e-6
    # need to add these
    meas_file = pmag.resolve_file_name(meas_file, output_dir_path)
    spec_file = pmag.resolve_file_name(spec_file, output_dir_path)
    samp_file = pmag.resolve_file_name(samp_file, output_dir_path)
    site_file = pmag.resolve_file_name(site_file, output_dir_path)
    loc_file = pmag.resolve_file_name(loc_file, output_dir_path)
    mag_file = pmag.resolve_file_name(mag_file, input_dir_path)

    if JR:
        if meth_code == "LP-NO":
            meth_code = ""
        meth_code = meth_code+":FS-C-DRILL-IODP:SP-SS-C:SO-V"
        meth_code = meth_code.strip(":")
        samp_con = '5'

    if not os.path.exists(mag_file):
        print("-E- could not find the input file {}".format(mag_file))
        return False, "could not find the input file {}".format(mag_file)

    # format variables
    mag_file = pmag.resolve_file_name(mag_file, input_dir_path)
    samp_con, Z, message = pmag.parse_samp_con(samp_con)
    if message:
        print(message)
        return False, message

    # the three moment components are written as -z, y, x on the JOIDES Resolution
    components = ['negz', 'y', 'x'] if JR else ['x', 'y', 'z']
    columns = ['specimen', 'step'] + components + [
        'expon', 'azimuth', 'dip', 'foliation_azimuth_of_dip', 'foliation_dip',
        'lineation_trend', 'lineation_plunge', 'param1', 'param2', 'param3', 'param4', 'dir_csd']
    rows = []
    for line_number, line in enumerate(pmag.open_file(mag_file), start=1):
        # REMA6 files can have null characters in place of the end of a line
        for record in line.split('\x00'):
            if not record.strip():
                continue
            values = _jr6_read_line(record)
            if values is None:
                message = ('{}: line {} cannot be read; a .jr6 line has the specimen, the step, 3 components, '
                           'the exponent, azimuth, dip, 4 bedding and lineation angles, P1-P4 and the '
                           'precision: {}').format(os.path.basename(mag_file), line_number, record.rstrip())
                print('-E- ' + message)
                return False, message
            rows.append(values)
    if not rows:
        print('No data')
        return False, "no data in {}".format(mag_file)
    data = pd.DataFrame(rows, columns=columns)
    data[components] = data[components].astype(np.float32)

    if JR:
        data['z'] = -data['negz']
        
    cart = np.array([data['x'], data['y'], data['z']]).transpose()
    dir_dat = pmag.cart2dir(cart).transpose()
    data['dir_dec'] = dir_dat[0]
    data['dir_inc'] = dir_dat[1]
    # the data are in A/m - this converts to Am^2
    data['magn_moment'] = dir_dat[2]*(10.0**data['expon'])*volume
    data['magn_volume'] = dir_dat[2] * \
        (10.0**data['expon'])  # A/m  - data in A/m

    # put data into magic tables
    MagRecs, SpecRecs, SampRecs, SiteRecs, LocRecs = [], [], [], [], []
    orientations, warned = {}, []
    first_specimen, conflicts, seen_specimens = {}, [], set()
    for rowNum, row in data.iterrows():
        MeasRec, SpecRec, SampRec, SiteRec, LocRec = {}, {}, {}, {}, {}
        specimen = row['specimen']
        if specnum:
            sample = specimen[:specnum]
        else:
            sample = specimen
        site = pmag.parse_site(sample, samp_con, Z)
        orientation, dec_rotation, message = _jr6_orientation(
            specimen, (row['azimuth'], row['dip']), (row['foliation_azimuth_of_dip'], row['foliation_dip']),
            (row['param1'], row['param2'], row['param3'], row['param4']))
        if message:
            print('-E- ' + message)
            return False, message
        if specimen != "" and specimen not in [x['specimen'] if 'specimen' in list(x.keys()) else "" for x in SpecRecs]:
            SpecRec['specimen'] = specimen
            SpecRec['sample'] = sample
            SpecRec["citations"] = "This study"
            SpecRec["analysts"] = user
            SpecRec['volume'] = volume
            SpecRecs.append(SpecRec)
        if sample != "" and sample not in [x['sample'] if 'sample' in list(x.keys()) else "" for x in SampRecs]:
            SampRec['sample'] = sample
            SampRec['site'] = site
            SampRec["citations"] = "This study"
            SampRec["analysts"] = user
            (SampRec['azimuth'], SampRec['dip'],
             SampRec['bed_dip_direction'], SampRec['bed_dip']) = orientation
            SampRec['method_codes'] = meth_code
            SampRecs.append(SampRec)
            orientations[sample] = orientation
            first_specimen[sample] = specimen
        elif sample in orientations and orientations[sample] != orientation and specimen not in warned:
            warned.append(specimen)
            if specimen not in seen_specimens:
                # the first line of another specimen of this sample has a different
                # orientation: the sample name (specnum) does not fit this file
                conflicts.append((specimen, first_specimen[sample], sample))
            else:
                print('-W- {} has a different orientation or bedding from an earlier line of sample {}; '
                      'the sample keeps the first'.format(specimen, sample))
        seen_specimens.add(specimen)
        if site != "" and site not in [x['site'] if 'site' in list(x.keys()) else "" for x in SiteRecs]:
            SiteRec['site'] = site
            SiteRec['location'] = location
            SiteRec["citations"] = "This study"
            SiteRec["analysts"] = user
            SiteRec['lat'] = lat
            SiteRec['lon'] = lon
            SiteRecs.append(SiteRec)
        if location != "" and location not in [x['location'] if 'location' in list(x.keys()) else "" for x in LocRecs]:
            LocRec['location'] = location
            LocRec["citations"] = "This study"
            LocRec["analysts"] = user
            LocRec['lat_n'] = lat
            LocRec['lon_e'] = lon
            LocRec['lat_s'] = lat
            LocRec['lon_w'] = lon
            LocRecs.append(LocRec)
        MeasRec["citations"] = "This study"
        MeasRec["analysts"] = user
        MeasRec["specimen"] = specimen
        MeasRec['software_packages'] = version_num
        MeasRec["meas_temp"] = '%8.3e' % (273)  # room temp in kelvin
        MeasRec["quality"] = 'g'
        MeasRec["standard"] = 'u'
        MeasRec["treat_step_num"] = 0
        treatment, message = _jr6_treatment(row['step'], meth_code)
        if message:
            print('-E- {}: {}'.format(specimen, message))
            return False, '{}: {}'.format(specimen, message)
        meas_type, MeasRec["treat_temp"], MeasRec["treat_ac_field"] = treatment
        MeasRec["magn_moment"] = str(row['magn_moment'])
        MeasRec["magn_volume"] = str(row['magn_volume'])
        if dec_rotation:
            row['dir_dec'] = (row['dir_dec'] + dec_rotation) % 360
        MeasRec["dir_dec"] = str(row['dir_dec'])
        MeasRec["dir_inc"] = str(row['dir_inc'])
        MeasRec['method_codes'] = meas_type
        MagRecs.append(MeasRec)

    if conflicts:
        message = _jr6_sample_conflicts(conflicts)
        print('-E- ' + message)
        return False, message

    MeasOuts = pmag.measurements_methods3(MagRecs, noave)
    _fill_required_codes(SpecRecs, SampRecs, MeasOuts)
    con = cb.Contribution(output_dir_path, read_tables=[])

    con.add_magic_table_from_data(dtype='specimens', data=SpecRecs)
    con.add_magic_table_from_data(dtype='samples', data=SampRecs)
    con.add_magic_table_from_data(dtype='sites', data=SiteRecs)
    con.add_magic_table_from_data(dtype='locations', data=LocRecs)
    con.add_magic_table_from_data(dtype='measurements', data=MeasOuts)

    con.tables['specimens'].write_magic_file(custom_name=spec_file)
    con.tables['samples'].write_magic_file(custom_name=samp_file)
    con.tables['sites'].write_magic_file(custom_name=site_file)
    con.tables['locations'].write_magic_file(custom_name=loc_file)
    con.tables['measurements'].write_magic_file(custom_name=meas_file)

    return True, meas_file



### JR6_txt_magic conversion

def _jr6_txt_blocks(lines):
    """
    Measurements of a REMA6 printout. Each is a block of lines that starts with
    the specimen, the step and the date,
        BM351 / A7                       12-18-2023
    followed by lines that start with their names and can be in any order.

    Parameters
    ----------
    lines : list of str

    Returns
    -------
    tuple : (blocks, message)
        blocks is a list of dictionaries with the specimen, step and date, the
        numbers of the lines SPEC.ANGLES, TECT.ANGLES (bedding; 0 0 if there is
        no such line), O.P: (P1-P4) and SPEC. S. (direction in specimen
        coordinates), and the Modulus in A/m as text. message is empty unless
        a block cannot be read.
    """
    n_numbers = {'SPEC.ANGLES': 2, 'TECT.ANGLES': 2, 'O.P:': 4, 'SPEC. S.': 2}
    blocks = []
    for line in lines:
        line = line.strip('\x01\x0c \r\n')
        first_line = re.match(r'(\S.*?)\s+/\s+(\S.*?)\s+(\d+-\d+-\d+)$', line)
        if first_line:
            specimen, step, date = first_line.groups()
            blocks.append({'specimen': specimen, 'step': step, 'date': date})
            continue
        if line.startswith('TILT Corr') and blocks and 'TECT.ANGLES' not in blocks[-1]:
            return [], 'the block {specimen} / {step} {date} has TILT Corr. but no line TECT.ANGLES'.format(**blocks[-1])
        name = next((name for name in list(n_numbers) + ['Modulus'] if line.startswith(name)), None)
        if name is None:
            continue
        if not blocks:
            return [], 'no line with specimen, step and date before: {}'.format(line)
        block = blocks[-1]
        where = '{} / {} {}'.format(block['specimen'], block['step'], block['date'])
        if name in block:
            return [], 'the block {} has two lines {}'.format(where, name)
        if name == 'Modulus':
            # 271.2E-03 A/m or 56.28 E-03A/m
            modulus = re.match(r'Modulus\s+(\d*\.?\d+)\s*(E[+-]\d+)\s*A/m', line)
            if modulus:
                block[name] = modulus.group(1) + modulus.group(2)
        else:
            number = int if name == 'O.P:' else float
            try:
                block[name] = [number(word) for word in line[len(name):].split()[:n_numbers[name]]]
            except ValueError:
                pass
        if len(block.get(name, '')) < n_numbers.get(name, 1):
            return [], 'the block {} has a line that cannot be read: {}'.format(where, line)
    for block in blocks:
        block.setdefault('TECT.ANGLES', [0., 0.])
        missing = [name for name in list(n_numbers) + ['Modulus'] if name not in block]
        if missing:
            return [], 'the block {} / {} {} has no line {}'.format(
                block['specimen'], block['step'], block['date'], ' or '.join(missing))
    return blocks, ''


def jr6_txt(mag_file, dir_path=".", input_dir_path="",
            meas_file="measurements.txt", spec_file="specimens.txt",
            samp_file="samples.txt", site_file="sites.txt", loc_file="locations.txt",
            user="", specnum=1, samp_con='1', location='unknown', lat='', lon='',
            noave=False, volume=12, timezone="UTC", meth_code="LP-NO"):

    """
    Converts JR6 .txt format files to MagIC measurements format files.

    The files are printouts of AGICO's REMA6, with a block of lines for each
    measurement. The directions in specimen coordinates (SPEC. S.) are given
    to the nearest degree; the .jr6 file of the same measurements, read with
    jr6_jr6, is more precise.

    Parameters
    ----------
    mag_file : str
        input file name
    dir_path : str
        working directory, default "."
    input_dir_path : str
        input file directory IF different from dir_path, default ""
    meas_file : str
        output measurement file name, default "measurements.txt"
    spec_file : str
        output specimen file name, default "specimens.txt"
    samp_file: str
        output sample file name, default "samples.txt"
    site_file : str
        output site file name, default "sites.txt"
    loc_file : str
        output location file name, default "locations.txt"
    user : str
        user name, default ""
    specnum : int
        number of characters to designate a specimen, default 1. If
        specimens of one sample have different orientations or bedding, the
        conversion stops and names them; set specnum=0 to make each
        specimen its own sample
    samp_con : str
        sample/site naming convention, default '1', see info below
    location : str
        location name, default "unknown"
    lat : float
        latitude, default ""
    lon : float
        longitude, default ""
    noave : bool
       do not average duplicate measurements, default False (so by default, DO average)
    volume : float
        volume in ccs, default 12
    timezone : timezone of date/time string in comment string, default UTC
    meth_code : str
        default "LP-NO". Steps that are numbers alone are read with
        LP-DIR-AF (mT) or LP-DIR-T (degrees C)

    Returns
    ---------
    Tuple : (True or False indicating if conversion was successful, meas_file name written)

    Info
    --------
    Orientation:
        The sample azimuth and dip (SPEC.ANGLES), the bedding (the first two
        numbers of TECT.ANGLES) and the orientation parameters P1-P4 (O.P) are
        converted as in jr6_jr6, so that the directions written, rotated with
        the sample azimuth and dip and with the bedding, are those printed as
        GEOGR.S. and TILT Corr.

    """

    version_num = pmag.get_version()
    input_dir_path, output_dir_path = pmag.fix_directories(input_dir_path, dir_path)
    mag_file = pmag.resolve_file_name(mag_file, input_dir_path)
    input_dir_path = os.path.split(mag_file)[0]
    specnum = - int(specnum)
    samp_con = str(samp_con)
    volume = float(volume) * 1e-6

    # format variables
    mag_file = pmag.resolve_file_name(mag_file, input_dir_path)
    samp_con, Z, message = pmag.parse_samp_con(samp_con)
    if message:
        print(message)
        return False, message

    # create data holders
    MeasRecs, SpecRecs, SampRecs, SiteRecs, LocRecs = [], [], [], [], []

    if not os.path.exists(mag_file):
        print("-E- could not find the input file {}".format(mag_file))
        return False, "could not find the input file {}".format(mag_file)
    blocks, message = _jr6_txt_blocks(pmag.open_file(mag_file))
    if message:
        message = '{}: {}'.format(os.path.basename(mag_file), message)
        print('-E- ' + message)
        return False, message
    if not blocks:
        print('No data')
        return False, "no data in {}".format(mag_file)

    orientations, warned = {}, []
    first_specimen, conflicts, seen_specimens = {}, [], set()
    # loop through records
    for block in blocks:
        specimen, demagLevel = block['specimen'], block['step']
        date = block['date'] + ":0:0:0"
        # Add data to various MagIC data tables.
        if specnum != 0:
            sample = specimen[:specnum]
        else:
            sample = specimen
        site = pmag.parse_site(sample, samp_con, Z)

        MeasRec, SpecRec, SampRec, SiteRec, LocRec = {}, {}, {}, {}, {}

        if specimen != "" and specimen not in [x['specimen'] if 'specimen' in list(x.keys()) else "" for x in SpecRecs]:
            SpecRec['specimen'] = specimen
            SpecRec['sample'] = sample
            SpecRec["citations"] = "This study"
            SpecRec["analysts"] = user
            SpecRec['volume'] = volume
            SpecRecs.append(SpecRec)
        orientation, dec_rotation, message = _jr6_orientation(
            specimen, block['SPEC.ANGLES'], block['TECT.ANGLES'], block['O.P:'])
        if message:
            print('-E- ' + message)
            return False, message
        if sample in orientations and orientations[sample] != orientation and specimen not in warned:
            warned.append(specimen)
            if specimen not in seen_specimens:
                conflicts.append((specimen, first_specimen[sample], sample))
            else:
                print('-W- {} has a different orientation or bedding from an earlier block of sample {}; '
                      'the sample keeps the first'.format(specimen, sample))
        seen_specimens.add(specimen)
        if sample != "" and sample not in [x['sample'] if 'sample' in list(x.keys()) else "" for x in SampRecs]:
            orientations[sample] = orientation
            first_specimen[sample] = specimen
            SampRec['sample'] = sample
            SampRec['site'] = site
            SampRec["citations"] = "This study"
            SampRec["analysts"] = user
            (SampRec['azimuth'], SampRec['dip'],
             SampRec['bed_dip_direction'], SampRec['bed_dip']) = orientation
            SampRec['method_codes'] = meth_code
            SampRecs.append(SampRec)
        if site != "" and site not in [x['site'] if 'site' in list(x.keys()) else "" for x in SiteRecs]:
            SiteRec['site'] = site
            SiteRec['location'] = location
            SiteRec["citations"] = "This study"
            SiteRec["analysts"] = user
            SiteRec['lat'] = lat
            SiteRec['lon'] = lon
            SiteRecs.append(SiteRec)
        if location != "" and location not in [x['location'] if 'location' in list(x.keys()) else "" for x in LocRecs]:
            LocRec['location'] = location
            LocRec["citations"] = "This study"
            LocRec["analysts"] = user
            LocRec['lat_n'] = lat
            LocRec['lon_e'] = lon
            LocRec['lat_s'] = lat
            LocRec['lon_w'] = lon
            LocRecs.append(LocRec)

        local = pytz.timezone(timezone)
        try:
            naive = datetime.datetime.strptime(date, "%m-%d-%Y:%H:%M:%S")
        except ValueError:
            message = '{} / {}: the date {} is not month-day-year'.format(specimen, demagLevel, block['date'])
            print('-E- ' + message)
            return False, message
        local_dt = local.localize(naive, is_dst=None)
        utc_dt = local_dt.astimezone(pytz.utc)
        timestamp = utc_dt.strftime("%Y-%m-%dT%H:%M:%S")+"Z"
        MeasRec["specimen"] = specimen
        MeasRec["timestamp"] = timestamp
        MeasRec['description'] = ''
        MeasRec["citations"] = "This study"
        MeasRec['software_packages'] = version_num
        MeasRec["meas_temp"] = '%8.3e' % (273)  # room temp in kelvin
        MeasRec["quality"] = 'g'
        MeasRec["standard"] = 'u'
        MeasRec["treat_step_num"] = 0
        treatment, message = _jr6_treatment(demagLevel, meth_code)
        if message:
            print('-E- {}: {}'.format(specimen, message))
            return False, '{}: {}'.format(specimen, message)
        meas_type, MeasRec["treat_temp"], MeasRec["treat_ac_field"] = treatment
        specimenDec, specimenInc = block['SPEC. S.']
        if dec_rotation:
            specimenDec = (specimenDec + dec_rotation) % 360.
        MeasRec["magn_moment"] = str(float(block['Modulus'])*volume)  # Am^2
        MeasRec["magn_volume"] = block['Modulus']  # A/m
        MeasRec["dir_dec"] = '%g' % specimenDec
        MeasRec["dir_inc"] = '%g' % specimenInc
        MeasRec['method_codes'] = meas_type
        MeasRecs.append(MeasRec)

    if conflicts:
        message = _jr6_sample_conflicts(conflicts)
        print('-E- ' + message)
        return False, message

    MeasOuts = pmag.measurements_methods3(MeasRecs, noave)
    _fill_required_codes(SpecRecs, SampRecs, MeasOuts)
    con = cb.Contribution(output_dir_path, read_tables=[])

    con.add_magic_table_from_data(dtype='specimens', data=SpecRecs)
    con.add_magic_table_from_data(dtype='samples', data=SampRecs)
    con.add_magic_table_from_data(dtype='sites', data=SiteRecs)
    con.add_magic_table_from_data(dtype='locations', data=LocRecs)
    con.add_magic_table_from_data(dtype='measurements', data=MeasOuts)

    con.tables['specimens'].write_magic_file(custom_name=spec_file,dir_path=dir_path)
    con.tables['samples'].write_magic_file(custom_name=samp_file,dir_path=dir_path)
    con.tables['sites'].write_magic_file(custom_name=site_file,dir_path=dir_path)
    con.tables['locations'].write_magic_file(custom_name=loc_file,dir_path=dir_path)
    con.tables['measurements'].write_magic_file(custom_name=meas_file,dir_path=dir_path)

    return True, meas_file


def k15(k15file, dir_path='.', input_dir_path='',
        meas_file='measurements.txt', aniso_outfile='specimens.txt',
        samp_file="samples.txt", result_file ="rmag_anisotropy.txt",
        specnum=0, sample_naming_con='1', location="unknown",
        data_model_num=3, site_file="sites.txt"):
    """
    converts .k15 format data to MagIC  format.
    assumes Jelinek Kappabridge measurement scheme.

    Parameters
    ----------
    k15file : str
        input file name
    dir_path : str
        output file directory, default "."
    input_dir_path : str
        input file directory IF different from dir_path, default ""
    meas_file : str
        output measurement file name, default "measurements.txt"
    aniso_outfile : str
        output specimen file name, default "specimens.txt"
    samp_file: str
        output sample file name, default "samples.txt"
    aniso_results_file : str
        output result file name, default "rmag_results.txt", data model 2 only
    specnum : int
        number of characters to designate a specimen, default 0
    samp_con : str
        sample/site naming convention, default '1', see info below
    location : str
        location name, default "unknown"
    data_model_num : int
        MagIC data model [2, 3], default 3
    site_file : str
        output site file name, default "sites.txt", data model 3 only

    Returns
    --------
    type - Tuple : (True or False indicating if conversion was successful, samp_file name written)


    Info
    --------
      Infile format:
          name [az,pl,strike,dip], followed by
          3 rows of 5 measurements for each specimen

       Sample naming convention:
            [1] XXXXY: where XXXX is an arbitrary length site designation and Y
                is the single character sample designation.  e.g., TG001a is the
                first sample from site TG001.    [default]
            [2] XXXX-YY: YY sample from site XXXX (XXX, YY of arbitrary length)
            [3] XXXX.YY: YY sample from site XXXX (XXX, YY of arbitrary length)
            [4-Z] XXXXYYY:  YYY is sample designation with Z characters from site XXX
            [5] site name same as sample
            [6] site name entered in site_name column in the orient.txt format input file  -- NOT CURRENTLY SUPPORTED
            [7-Z] [XXXX]YYY:  XXXX is site designation with Z characters with sample name XXXXYYYY
            NB: all others you will have to customize your self
                 or e-mail ltauxe@ucsd.edu for help.

    """
    #
    # initialize some variables
    #
    input_dir_path, output_dir_path = pmag.fix_directories(input_dir_path, dir_path)
    version_num = pmag.get_version()
    syn = 0
    itilt, igeo, linecnt, key = 0, 0, 0, ""
    first_save = 1
    k15 = []
    citation = 'This study'

    data_model_num = int(float(data_model_num))

    # set column names for MagIC 3
    spec_name_col = 'specimen'  #
    samp_name_col = 'sample'   #
    site_name_col = 'site'   #
    loc_name_col = 'location' #
    citation_col = 'citations'
    method_col = 'method_codes'
    site_description_col = 'description'
    expedition_col = 'expedition_name'
    instrument_col = 'instrument_codes'
    experiment_col = 'experiments'
    analyst_col = 'analysts'
    quality_col = 'quality'
    aniso_quality_col = 'result_quality'
    meas_standard_col = 'standard'
    meas_description_col = 'description'
    aniso_type_col = 'aniso_type'
    aniso_unit_col = 'aniso_s_unit'
    aniso_n_col = 'aniso_s_n_measurements'
    azimuth_col = 'azimuth'
    spec_volume_col = 'volume'
    samp_dip_col = 'dip'
    bed_dip_col = 'bed_dip'
    bed_dip_direction_col = 'bed_dip_direction'
    chi_vol_col = 'susc_chi_volume'
    aniso_sigma_col = 'aniso_s_sigma'
    aniso_unit_col = 'aniso_s_unit'
    aniso_tilt_corr_col = 'aniso_tilt_correction'
    meas_table_name = 'measurements'
    spec_table_name = 'specimens'
    samp_table_name = 'samples'
    site_table_name = 'sites'
    meas_name_col = 'measurement'
    meas_time_col = 'timestamp'
    meas_ac_col = 'meas_field_ac'
    meas_temp_col = "meas_temp"
    #
    software_col = 'software_packages'
    description_col = 'description' # sites.description
    treat_temp_col = 'treat_temp'
    meas_orient_phi_col = "meas_orient_phi"
    meas_orient_theta_col = "meas_orient_theta"
    aniso_mean_col = 'aniso_s_mean'
    result_description_col = "description"

    # set defaults correctly for MagIC 2
    if data_model_num == 2:
        if meas_file == 'measurements.txt':
            meas_file = 'magic_measurements.txt'
        if samp_file == 'samples.txt':
            samp_file = 'er_samples.txt'
        if aniso_outfile == 'specimens.txt':
            aniso_outfile = 'rmag_anisotropy.txt'

    # set column names for MagIC 2
    if data_model_num == 2:
        spec_name_col = 'er_specimen_name'
        samp_name_col = 'er_sample_name'
        site_name_col = 'er_site_name'
        loc_name_col = 'er_location_name'
        citation_col = 'er_citation_names'
        method_col = 'magic_method_codes'
        site_description_col = 'site_description'
        expedition_col = 'er_expedition_name'
        instrument_col = 'magic_instrument_codes'
        experiment_col = 'magic_experiment_names'
        analyst_col = 'er_analyst_mail_names'
        quality_col = 'measurement_flag'
        aniso_quality_col = 'anisotropy_flag'
        meas_standard_col = 'measurement_standard'
        meas_description_col = 'measurement_description'
        aniso_type_col = 'anisotropy_type'
        aniso_unit_col = 'anisotropy_unit'
        aniso_n_col = 'anisotropy_n'
        azimuth_col = 'sample_azimuth'
        spec_volume_col = 'specimen_volume'
        samp_dip_col = 'sample_dip'
        bed_dip_col = 'sample_bed_dip'
        bed_dip_direction_col = 'sample_bed_dip_direction'
        chi_vol_col = 'measurement_chi_volume'
        aniso_sigma_col = 'anisotropy_sigma'
        aniso_unit_col = 'anisotropy_unit'
        aniso_tilt_corr_col = 'anisotropy_tilt_correction'
        meas_table_name = 'magic_measurements'
        spec_table_name = 'er_specimens'
        samp_table_name = 'er_samples'
        site_table_name = 'er_sites'
        meas_name_col = 'measurement_number'
        meas_time_col = 'measurement_date'
        meas_ac_col = 'measurement_lab_field_ac'
        meas_temp_col = "measurement_temp"
        #
        software_col = 'magic_software_packages'
        description_col = 'rmag_result_name'
        treat_temp_col = 'treatment_temp'
        meas_temp_col = "measurement_temp"
        meas_orient_phi_col = "measurement_orient_phi"
        meas_orient_theta_col = "measurement_orient_theta"
        aniso_mean_col = 'anisotropy_mean'
        result_description_col = "result_description"


# pick off stuff from command line
    Z = ""
    sample_naming_con = str(sample_naming_con)
    sample_naming_con, Z, message = pmag.parse_samp_con(sample_naming_con)
    if message:
        print(message)
        return False, message
    if sample_naming_con == '6':
        Samps, filetype = pmag.magic_read(
            os.path.join(input_dir_path, samp_table_name + ".txt"))
    samp_file = pmag.resolve_file_name(samp_file, output_dir_path)
    site_file = pmag.resolve_file_name(site_file, output_dir_path)
    meas_file = pmag.resolve_file_name(meas_file, output_dir_path)
    aniso_outfile = pmag.resolve_file_name(aniso_outfile, output_dir_path)
    result_file = pmag.resolve_file_name(result_file, output_dir_path)
    k15file = pmag.resolve_file_name(k15file, input_dir_path)
    if not os.path.exists(k15file):
        print(k15file)
        return False, "You must provide a valid k15 format file"
    samplist = []
    try:
        SampRecs, filetype = pmag.magic_read(
            samp_file)  # append new records to existing
        for samp in SampRecs:
            if samp[samp_name_col] not in samplist:
                samplist.append(samp[samp_name_col])
    except IOError:
        SampRecs = []
    SiteRecs, sitelist = [], []
    if data_model_num == 3:
        SiteRecs, filetype = pmag.magic_read(site_file)  # append new records to existing
        sitelist = [site.get(site_name_col) for site in SiteRecs]
    # measurement directions for Jelinek 1977 protocol:
    Decs = [315, 225, 180, 135, 45, 90, 270, 270, 270, 90, 180, 180, 0, 0, 0]
    Incs = [0, 0, 0, 0, 0, -45, -45, 0, 45, 45, 45, -45, -90, -45, 45]
    # some defaults to read in  .k15 file format
    # list of measurements and default number of characters for specimen ID
# some magic default definitions
    #
    # read in data
    with open(k15file, 'r') as finput:
        lines = finput.readlines()
    MeasRecs, SpecRecs, AnisRecs, ResRecs = [], [], [], []
    # read in data
    MeasRec, SpecRec, SampRec, SiteRec, AnisRec, ResRec = {}, {}, {}, {}, {}, {}
    for line in lines:
        linecnt += 1
        rec = line.split()
        if linecnt == 1:
            MeasRec[method_col] = ""
            SpecRec[method_col] = ""
            SampRec[method_col] = ""
            AnisRec[method_col] = ""
            SiteRec[method_col] = ""
            ResRec[method_col] = ""
            MeasRec[software_col] = version_num
            SpecRec[software_col] = version_num
            SampRec[software_col] = version_num
            AnisRec[software_col] = version_num
            SiteRec[software_col] = version_num
            ResRec[software_col] = version_num
            MeasRec[method_col] = "LP-X:LP-AN-MS"
            MeasRec[quality_col] = "g"
            MeasRec[meas_standard_col] = "u"
            MeasRec[citation_col] = "This study"
            SpecRec[citation_col] = "This study"
            SampRec[citation_col] = "This study"
            AnisRec[citation_col] = "This study"
            ResRec[citation_col] = "This study"
            MeasRec[spec_name_col] = rec[0]
            # the experiment of the measurements, which the anisotropy records
            # refer to; no colon, since specimens.experiments is a colon-
            # separated list in data model 3
            experiment_sep = ':' if data_model_num == 2 else '_'
            AnisRec[experiment_col] = rec[0] + experiment_sep + "LP-AN-MS"
            ResRec[experiment_col] = rec[0] + experiment_sep + "LP-AN-MS"
            SpecRec[spec_name_col] = rec[0]
            AnisRec[spec_name_col] = rec[0]
            SampRec[spec_name_col] = rec[0]
            if data_model_num == 2:
                ResRec[description_col] = rec[0]
            if data_model_num == 3:
                ResRec[spec_name_col] = rec[0]
            specnum = int(specnum)
            if specnum != 0:
                MeasRec[samp_name_col] = rec[0][:-specnum]
            if specnum == 0:
                MeasRec[samp_name_col] = rec[0]
            SampRec[samp_name_col] = MeasRec[samp_name_col]
            SpecRec[samp_name_col] = MeasRec[samp_name_col]
            AnisRec[samp_name_col] = MeasRec[samp_name_col]
            if data_model_num == 3:
                ResRec[samp_name_col] = MeasRec[samp_name_col]
            else:
                ResRec[samp_name_col + "s"] = MeasRec[samp_name_col]
            if sample_naming_con == "6":
                for samp in Samps:
                    if samp[samp_name_col] == AnisRec[samp_name_col]:
                        sitename = samp[site_name_col]
                        location = samp[loc_name_col]
            elif sample_naming_con != "":
                sitename = pmag.parse_site(
                    AnisRec[samp_name_col], sample_naming_con, Z)
            MeasRec[site_name_col] = sitename
            MeasRec[loc_name_col] = location
            SampRec[site_name_col] = MeasRec[site_name_col]
            SpecRec[site_name_col] = MeasRec[site_name_col]
            AnisRec[site_name_col] = MeasRec[site_name_col]
            ResRec[loc_name_col] = location
            ResRec[site_name_col] = MeasRec[site_name_col]
            if data_model_num == 2:
                ResRec[site_name_col + "s"] = MeasRec[site_name_col]
            SampRec[loc_name_col] = MeasRec[loc_name_col]
            SpecRec[loc_name_col] = MeasRec[loc_name_col]
            AnisRec[loc_name_col] = MeasRec[loc_name_col]
            if data_model_num == 2 :
                ResRec[loc_name_col + "s"] = MeasRec[loc_name_col]
            # a specimen without orientation or bedding has no geographic or tilt corrected tensor
            igeo, itilt = 0, 0
            if len(rec) >= 3:
                SampRec[azimuth_col], SampRec[samp_dip_col] = rec[1], rec[2]
                az, pl, igeo = float(rec[1]), float(rec[2]), 1
            if len(rec) == 5:
                SampRec[bed_dip_direction_col], SampRec[bed_dip_col] = '%7.1f' % (
                    90. + float(rec[3])), (rec[4])
                bed_az, bed_dip, itilt, igeo = 90. + \
                    float(rec[3]), float(rec[4]), 1, 1
        else:
            for i in range(5):
                # assume measurements in micro SI
                k15.append(1e-6 * float(rec[i]))
            if linecnt == 4:
                sbar, sigma, bulk = pmag.dok15_s(k15)
                # a diamagnetic tensor keeps its sign (trace -1); one whose principal values
                # have both signs is written in SI
                sign, tensor, s_unit, sign_note = _ams_tensor_sign(sbar, bulk)
                s_format = '{:12.10f}'
                if s_unit == 'SI':
                    sbar, sigma, s_format = tensor, sigma * abs(3 * bulk), '{:.6e}'
                if sign_note:
                    print('-W- {}: {}'.format(MeasRec[spec_name_col], sign_note))
                hpars = pmag.dohext(9, sigma, sbar)
                MeasRec[treat_temp_col] = '%8.3e' % (
                    273)  # room temp in kelvin
                MeasRec[meas_temp_col] = '%8.3e' % (
                    273)  # room temp in kelvin
                for i in range(15):
                    NewMeas = copy.deepcopy(MeasRec)
                    NewMeas[meas_orient_phi_col] = '%7.1f' % (Decs[i])
                    NewMeas[meas_orient_theta_col] = '%7.1f' % (Incs[i])
                    NewMeas[chi_vol_col] = '%12.10f' % (k15[i])
                    NewMeas[meas_name_col] = '%i' % (i + 1)
                    if data_model_num == 2:
                        NewMeas["magic_experiment_name"] = MeasRec[spec_name_col] + ":LP-AN-MS"
                    else:
                        NewMeas["experiment"] = MeasRec[spec_name_col] + "_LP-AN-MS"
                        # measurement names are unique in a MagIC 3 contribution
                        NewMeas[meas_name_col] = '{}-{}'.format(NewMeas["experiment"], i + 1)
                        # in data model 3 the sample, site and location are
                        # in the specimens, samples and sites tables
                        for key in (samp_name_col, site_name_col, loc_name_col):
                            NewMeas.pop(key)
                    MeasRecs.append(NewMeas)
                if SampRec[samp_name_col] not in samplist:
                    if data_model_num == 3:
                        SampRec.pop(spec_name_col)
                        SampRec.pop(loc_name_col)
                    SampRecs.append(SampRec)
                    samplist.append(SampRec[samp_name_col])
                if data_model_num == 3 and MeasRec[site_name_col] not in sitelist:
                    SiteRecs.append({site_name_col: MeasRec[site_name_col],
                                     loc_name_col: MeasRec[loc_name_col],
                                     citation_col: citation})
                    sitelist.append(MeasRec[site_name_col])
                SpecRecs.append(SpecRec)
                AnisRec[aniso_type_col] = "AMS"
                ResRec[aniso_type_col] = "AMS"
                s1_val, s2_val, s3_val, s4_val, s5_val, s6_val = (s_format.format(v) for v in sbar)
                # MAgIC 2
                if data_model_num == 2:
                    AnisRec["anisotropy_s1"] = s1_val
                    AnisRec["anisotropy_s2"] = s2_val
                    AnisRec["anisotropy_s3"] = s3_val
                    AnisRec["anisotropy_s4"] = s4_val
                    AnisRec["anisotropy_s5"] = s5_val
                    AnisRec["anisotropy_s6"] = s6_val
                # MagIC 3
                else:
                    vals = [s1_val, s2_val, s3_val, s4_val, s5_val, s6_val]
                    AnisRec['aniso_s'] = ":".join([str(v).strip() for v in vals])
                AnisRec[aniso_mean_col] = '%12.10f' % (bulk)
                AnisRec[aniso_sigma_col] = '%12.10f' % (sigma)
                AnisRec[aniso_mean_col] = '{:12.10f}'.format(bulk)
                AnisRec[aniso_sigma_col] = s_format.format(sigma)
                # dok15_s returns the tensor normalized by the absolute value of its trace
                AnisRec[aniso_unit_col] = s_unit
                if sign_note:
                    AnisRec[result_description_col] = sign_note
                AnisRec[aniso_n_col] = '15'
                AnisRec[aniso_tilt_corr_col] = '-1'
                AnisRec[method_col] = 'LP-X:AE-H:LP-AN-MS'
                AnisRecs.append(AnisRec)
                ResRec[method_col] = 'LP-X:AE-H:LP-AN-MS'
                ResRec[aniso_tilt_corr_col] = '-1'

                if data_model_num == 3:
                    aniso_v1 = ':'.join([str(float(np.real(i))) for i in (hpars['t1'], hpars['v1_dec'], hpars['v1_inc'],  hpars['v2_dec'], hpars['v2_inc'], hpars['e12'], hpars['v3_dec'], hpars['v3_inc'], hpars['e13'])])
                    aniso_v2 = ':'.join([str(float(np.real(i))) for i in (hpars['t2'], hpars['v2_dec'], hpars['v2_inc'], hpars['v1_dec'], hpars['v1_inc'], hpars['e12'], hpars['v3_dec'], hpars['v3_inc'], hpars['e23'])])
                    aniso_v3 = ':'.join([str(float(np.real(i))) for i in (hpars['t3'], hpars['v3_dec'], hpars['v3_inc'], hpars['v1_dec'], hpars['v1_inc'], hpars['e13'], hpars['v2_dec'], hpars['v2_inc'], hpars['e23'])])
                    ResRec['aniso_v1'] = aniso_v1
                    ResRec['aniso_v2'] = aniso_v2
                    ResRec['aniso_v3'] = aniso_v3
                else: # data model 2
                    ResRec["anisotropy_t1"] = '%12.10f' % (hpars['t1'])
                    ResRec["anisotropy_t2"] = '%12.10f' % (hpars['t2'])
                    ResRec["anisotropy_t3"] = '%12.10f' % (hpars['t3'])
                    ResRec["anisotropy_fest"] = '%12.10f' % (hpars['F'])
                    ResRec["anisotropy_ftest12"] = '%12.10f' % (hpars['F12'])
                    ResRec["anisotropy_ftest23"] = '%12.10f' % (hpars['F23'])
                    ResRec["anisotropy_v1_dec"] = '%7.1f' % (hpars['v1_dec'])
                    ResRec["anisotropy_v2_dec"] = '%7.1f' % (hpars['v2_dec'])
                    ResRec["anisotropy_v3_dec"] = '%7.1f' % (hpars['v3_dec'])
                    ResRec["anisotropy_v1_inc"] = '%7.1f' % (hpars['v1_inc'])
                    ResRec["anisotropy_v2_inc"] = '%7.1f' % (hpars['v2_inc'])
                    ResRec["anisotropy_v3_inc"] = '%7.1f' % (hpars['v3_inc'])
                    ResRec['anisotropy_v1_eta_dec'] = ResRec['anisotropy_v2_dec']
                    ResRec['anisotropy_v1_eta_inc'] = ResRec['anisotropy_v2_inc']
                    ResRec['anisotropy_v1_zeta_dec'] = ResRec['anisotropy_v3_dec']
                    ResRec['anisotropy_v1_zeta_inc'] = ResRec['anisotropy_v3_inc']
                    ResRec['anisotropy_v2_eta_dec'] = ResRec['anisotropy_v1_dec']
                    ResRec['anisotropy_v2_eta_inc'] = ResRec['anisotropy_v1_inc']
                    ResRec['anisotropy_v2_zeta_dec'] = ResRec['anisotropy_v3_dec']
                    ResRec['anisotropy_v2_zeta_inc'] = ResRec['anisotropy_v3_inc']
                    ResRec['anisotropy_v3_eta_dec'] = ResRec['anisotropy_v1_dec']
                    ResRec['anisotropy_v3_eta_inc'] = ResRec['anisotropy_v1_inc']
                    ResRec['anisotropy_v3_zeta_dec'] = ResRec['anisotropy_v2_dec']
                    ResRec['anisotropy_v3_zeta_inc'] = ResRec['anisotropy_v2_inc']
                    ResRec["anisotropy_v1_eta_semi_angle"] = '%7.1f' % (
                        hpars['e12'])
                    ResRec["anisotropy_v1_zeta_semi_angle"] = '%7.1f' % (
                        hpars['e13'])
                    ResRec["anisotropy_v2_eta_semi_angle"] = '%7.1f' % (
                        hpars['e12'])
                    ResRec["anisotropy_v2_zeta_semi_angle"] = '%7.1f' % (
                        hpars['e23'])
                    ResRec["anisotropy_v3_eta_semi_angle"] = '%7.1f' % (
                        hpars['e13'])
                    ResRec["anisotropy_v3_zeta_semi_angle"] = '%7.1f' % (
                        hpars['e23'])
                ResRec[result_description_col] = 'Critical F: ' + hpars["F_crit"] + ';Critical F12/F13: ' + hpars["F12_crit"]
                if sign_note:
                    ResRec[result_description_col] += '; ' + sign_note
                #
                ResRecs.append(ResRec)
                if igeo == 1:
                    sbarg = pmag.dosgeo(sbar, az, pl)
                    hparsg = pmag.dohext(9, sigma, sbarg)
                    AnisRecG = copy.copy(AnisRec)
                    ResRecG = copy.copy(ResRec)
                    if data_model_num == 3:
                        AnisRecG["aniso_s"] = ":".join(s_format.format(i) for i in sbarg)
                    if data_model_num == 2:
                        AnisRecG["anisotropy_s1"] = '%12.10f' % (sbarg[0])
                        AnisRecG["anisotropy_s2"] = '%12.10f' % (sbarg[1])
                        AnisRecG["anisotropy_s3"] = '%12.10f' % (sbarg[2])
                        AnisRecG["anisotropy_s4"] = '%12.10f' % (sbarg[3])
                        AnisRecG["anisotropy_s5"] = '%12.10f' % (sbarg[4])
                        AnisRecG["anisotropy_s6"] = '%12.10f' % (sbarg[5])

                    AnisRecG[aniso_tilt_corr_col] = '0'
                    ResRecG[aniso_tilt_corr_col] = '0'

                    if data_model_num == 3:
                        aniso_v1 = ':'.join([str(float(np.real(i))) for i in (hparsg['t1'], hparsg['v1_dec'], hparsg['v1_inc'],  hparsg['v2_dec'], hparsg['v2_inc'], hparsg['e12'], hparsg['v3_dec'], hparsg['v3_inc'], hparsg['e13'])])
                        aniso_v2 = ':'.join([str(float(np.real(i))) for i in (hparsg['t2'], hparsg['v2_dec'], hparsg['v2_inc'], hparsg['v1_dec'], hparsg['v1_inc'], hparsg['e12'], hparsg['v3_dec'], hparsg['v3_inc'], hparsg['e23'])])
                        aniso_v3 = ':'.join([str(float(np.real(i))) for i in (hparsg['t3'], hparsg['v3_dec'], hparsg['v3_inc'], hparsg['v1_dec'], hparsg['v1_inc'], hparsg['e13'], hparsg['v2_dec'], hparsg['v2_inc'], hparsg['e23'])])
                        ResRecG['aniso_v1'] = aniso_v1
                        ResRecG['aniso_v2'] = aniso_v2
                        ResRecG['aniso_v3'] = aniso_v3
                    #
                    if data_model_num == 2:
                        ResRecG["anisotropy_v1_dec"] = '%7.1f' % (hparsg['v1_dec'])
                        ResRecG["anisotropy_v2_dec"] = '%7.1f' % (hparsg['v2_dec'])
                        ResRecG["anisotropy_v3_dec"] = '%7.1f' % (hparsg['v3_dec'])
                        ResRecG["anisotropy_v1_inc"] = '%7.1f' % (hparsg['v1_inc'])
                        ResRecG["anisotropy_v2_inc"] = '%7.1f' % (hparsg['v2_inc'])
                        ResRecG["anisotropy_v3_inc"] = '%7.1f' % (hparsg['v3_inc'])
                        ResRecG['anisotropy_v1_eta_dec'] = ResRecG['anisotropy_v2_dec']
                        ResRecG['anisotropy_v1_eta_inc'] = ResRecG['anisotropy_v2_inc']
                        ResRecG['anisotropy_v1_zeta_dec'] = ResRecG['anisotropy_v3_dec']
                        ResRecG['anisotropy_v1_zeta_inc'] = ResRecG['anisotropy_v3_inc']
                        ResRecG['anisotropy_v2_eta_dec'] = ResRecG['anisotropy_v1_dec']
                        ResRecG['anisotropy_v2_eta_inc'] = ResRecG['anisotropy_v1_inc']
                        ResRecG['anisotropy_v2_zeta_dec'] = ResRecG['anisotropy_v3_dec']
                        ResRecG['anisotropy_v2_zeta_inc'] = ResRecG['anisotropy_v3_inc']
                        ResRecG['anisotropy_v3_eta_dec'] = ResRecG['anisotropy_v1_dec']
                        ResRecG['anisotropy_v3_eta_inc'] = ResRecG['anisotropy_v1_inc']
                        ResRecG['anisotropy_v3_zeta_dec'] = ResRecG['anisotropy_v2_dec']
                        ResRecG['anisotropy_v3_zeta_inc'] = ResRecG['anisotropy_v2_inc']
                    #
                    ResRecG[result_description_col] = ResRec[result_description_col]
                    ResRecs.append(ResRecG)
                    AnisRecs.append(AnisRecG)
                if itilt == 1:
                    sbart = pmag.dostilt(sbarg, bed_az, bed_dip)
                    hparst = pmag.dohext(9, sigma, sbart)
                    AnisRecT = copy.copy(AnisRec)
                    ResRecT = copy.copy(ResRec)
                    if data_model_num == 3:
                        AnisRecT["aniso_s"] = ":".join(s_format.format(i) for i in sbart)
                        AnisRecT[aniso_tilt_corr_col] = '100'
                        aniso_v1 = ':'.join([str(float(np.real(i))) for i in (hparst['t1'], hparst['v1_dec'], hparst['v1_inc'],  hparst['v2_dec'], hparst['v2_inc'], hparst['e12'], hparst['v3_dec'], hparst['v3_inc'], hparst['e13'])])
                        aniso_v2 = ':'.join([str(float(np.real(i))) for i in (hparst['t2'], hparst['v2_dec'], hparst['v2_inc'], hparst['v1_dec'], hparst['v1_inc'], hparst['e12'], hparst['v3_dec'], hparst['v3_inc'], hparst['e23'])])
                        aniso_v3 = ':'.join([str(float(np.real(i))) for i in (hparst['t3'], hparst['v3_dec'], hparst['v3_inc'], hparst['v1_dec'], hparst['v1_inc'], hparst['e13'], hparst['v2_dec'], hparst['v2_inc'], hparst['e23'])])
                        ResRecT['aniso_v1'] = aniso_v1
                        ResRecT['aniso_v2'] = aniso_v2
                        ResRecT['aniso_v3'] = aniso_v3
                    #
                    if data_model_num == 2:
                        AnisRecT["anisotropy_s1"] = '%12.10f' % (sbart[0])
                        AnisRecT["anisotropy_s2"] = '%12.10f' % (sbart[1])
                        AnisRecT["anisotropy_s3"] = '%12.10f' % (sbart[2])
                        AnisRecT["anisotropy_s4"] = '%12.10f' % (sbart[3])
                        AnisRecT["anisotropy_s5"] = '%12.10f' % (sbart[4])
                        AnisRecT["anisotropy_s6"] = '%12.10f' % (sbart[5])
                        AnisRecT["anisotropy_tilt_correction"] = '100'
                        ResRecT["anisotropy_v1_dec"] = '%7.1f' % (hparst['v1_dec'])
                        ResRecT["anisotropy_v2_dec"] = '%7.1f' % (hparst['v2_dec'])
                        ResRecT["anisotropy_v3_dec"] = '%7.1f' % (hparst['v3_dec'])
                        ResRecT["anisotropy_v1_inc"] = '%7.1f' % (hparst['v1_inc'])
                        ResRecT["anisotropy_v2_inc"] = '%7.1f' % (hparst['v2_inc'])
                        ResRecT["anisotropy_v3_inc"] = '%7.1f' % (hparst['v3_inc'])
                        ResRecT['anisotropy_v1_eta_dec'] = ResRecT['anisotropy_v2_dec']
                        ResRecT['anisotropy_v1_eta_inc'] = ResRecT['anisotropy_v2_inc']
                        ResRecT['anisotropy_v1_zeta_dec'] = ResRecT['anisotropy_v3_dec']
                        ResRecT['anisotropy_v1_zeta_inc'] = ResRecT['anisotropy_v3_inc']
                        ResRecT['anisotropy_v2_eta_dec'] = ResRecT['anisotropy_v1_dec']
                        ResRecT['anisotropy_v2_eta_inc'] = ResRecT['anisotropy_v1_inc']
                        ResRecT['anisotropy_v2_zeta_dec'] = ResRecT['anisotropy_v3_dec']
                        ResRecT['anisotropy_v2_zeta_inc'] = ResRecT['anisotropy_v3_inc']
                        ResRecT['anisotropy_v3_eta_dec'] = ResRecT['anisotropy_v1_dec']
                        ResRecT['anisotropy_v3_eta_inc'] = ResRecT['anisotropy_v1_inc']
                        ResRecT['anisotropy_v3_zeta_dec'] = ResRecT['anisotropy_v2_dec']
                        ResRecT['anisotropy_v3_zeta_inc'] = ResRecT['anisotropy_v2_inc']
                    #
                    ResRecT[aniso_tilt_corr_col] = '100'
                    ResRecT[result_description_col] = 'Critical F: ' + \
                        hparst["F_crit"] + ';Critical F12/F13: ' + \
                        hparst["F12_crit"]
                    ResRecs.append(ResRecT)
                    AnisRecs.append(AnisRecT)
                k15, linecnt = [], 0
                MeasRec, SpecRec, SampRec, SiteRec, AnisRec, ResRec = {}, {}, {}, {}, {}, {}

    if data_model_num == 3:
        _fill_required_codes([], SampRecs, [])
    # samples
    pmag.magic_write(samp_file, SampRecs, samp_table_name)
    # specimens / rmag_anisotropy / rmag_results
    if data_model_num == 3:
        AnisRecs.extend(ResRecs)
        SpecRecs = AnisRecs.copy()
        # the site and location of a specimen are in the samples and sites tables
        for SpecRec in SpecRecs:
            for key in (site_name_col, loc_name_col):
                SpecRec.pop(key, None)
        _fill_required_codes(SpecRecs, [], MeasRecs)
        SpecRecs, keys = pmag.fillkeys(SpecRecs)
        pmag.magic_write(aniso_outfile, SpecRecs, 'specimens')
        pmag.magic_write(site_file, SiteRecs, site_table_name)
        flist = [meas_file, aniso_outfile, samp_file, site_file]
    else:
        pmag.magic_write(aniso_outfile, AnisRecs, 'rmag_anisotropy')  # add to specimens?
        pmag.magic_write(result_file, ResRecs, 'rmag_results') # added to specimens (NOT sites)
        flist = [meas_file, samp_file, aniso_outfile, result_file]
    # measurements
    pmag.magic_write(meas_file, MeasRecs, meas_table_name)

    print("Data saved to: " + ", ".join(flist))
    return True, meas_file


### kly4s_magic conversion

def kly4s(infile, specnum=0, locname="unknown", inst='SIO-KLY4S',
          samp_con="1", or_con='5', user='', measfile='measurements.txt',
          aniso_outfile='rmag_anisotropy.txt', samp_infile='', spec_infile='',
          spec_outfile='specimens.txt', azdip_infile='', dir_path='.',
          input_dir_path='', data_model_num=3, samp_outfile='samples.txt',
          site_outfile='sites.txt'):
    """

    converts files generated by SIO kly4S labview program to MagIC formatted

    Parameters
    ----------
    infile :  str
        input file name
    specnum : int
        number of characters to designate a specimen, default 0
    locname : str
        location name, default "unknown"
    samp_con : str
        sample/site naming convention, default '1', see info below
    or_con : number
        orientation convention of an AZDIP file, default '5' (azimuth and plunge of the drill
        direction, as in ipmag.azdip_magic), see pmag.orient
    user : str
        user name, default ""
    measfile : str
        output measurement file name, default "measurements.txt"
    aniso_outfile : str
        output anisotropy file name, default "rmag_anisotropy.txt", data model 2 only
    samp_infile : str
        existing sample infile (not required), default ""
    spec_infile : str
        existing site infile (not required), default ""
    spec_outfile : str
        output specimen file name, default "specimens.txt"
    azdip_infile : str
        AZDIP file with orientations, will create sample output file
    dir_path : str
        output directory, default "."
    input_dir_path : str
        input file directory IF different from dir_path, default ""
    data_model_num : int
        MagIC data model 2 or 3, default 3
    samp_outfile : str
        sample output filename, default "samples.txt"
    site_outfile : str
        site output filename, default "sites.txt"

    Returns
    --------
    type - Tuple : (True or False indicating if conversion was successful, meas_file name written)


    Info
    ----------
    Orientation convention:
        [1] Lab arrow azimuth= mag_azimuth; Lab arrow dip=-field_dip
            i.e., field_dip is degrees from vertical down - the hade [default]
        [2] Lab arrow azimuth = mag_azimuth-90; Lab arrow dip = -field_dip
            i.e., mag_azimuth is strike and field_dip is hade
        [3] Lab arrow azimuth = mag_azimuth; Lab arrow dip = 90-field_dip
            i.e.,  lab arrow same as field arrow, but field_dip was a hade.
        [4] lab azimuth and dip are same as mag_azimuth, field_dip
        [5] lab azimuth is same as mag_azimuth,lab arrow dip=field_dip-90
        [6] Lab arrow azimuth = mag_azimuth-90; Lab arrow dip = 90-field_dip
        [7] all others you will have to either customize your
            self or e-mail ltauxe@ucsd.edu for help.

   Sample naming convention:
        [1] XXXXY: where XXXX is an arbitrary length site designation and Y
            is the single character sample designation.  e.g., TG001a is the
            first sample from site TG001.    [default]
        [2] XXXX-YY: YY sample from site XXXX (XXX, YY of arbitrary length)
        [3] XXXX.YY: YY sample from site XXXX (XXX, YY of arbitrary length)
        [4-Z] XXXX[YYY]:  YYY is sample designation with Z characters from site XXX
        [5] site name = sample name
        [6] site name entered in site_name column in the orient.txt format input file  -- NOT CURRENTLY SUPPORTED
        [7-Z] [XXX]YYY:  XXX is site designation with Z characters from samples  XXXYYY


    """

    # initialize variables
    # not used: #cont=0
    input_dir_path, output_dir_path = pmag.fix_directories(input_dir_path, dir_path)
    data_model_num = int(float(data_model_num))
    ask = 0
    Z = 1
    AniRecs, SpecRecs, SampRecs, MeasRecs = [], [], [], []
    AppSpec = 0

    # set defaults for MagIC 2
    if data_model_num == 2:
        if measfile == 'measurements.txt':
            measfile = 'magic_measurements.txt'
        if spec_outfile == 'specimens.txt':
            spec_outfile = 'er_specimens.txt'

    # format variables
    specnum = int(specnum)
    samp_con = str(samp_con)
    or_con = str(or_con)
    if azdip_infile:
        azdip_infile = os.path.join(input_dir_path, azdip_infile)
        azfile = open(azdip_infile, 'r')
        AzDipDat = azfile.readlines()
        azfile.close()
    amsfile = os.path.join(input_dir_path, infile)
    if spec_infile:
        spec_infile = os.path.join(input_dir_path, spec_infile)
        AppSpec = 1
    else:
        spec_outfile = os.path.join(output_dir_path, spec_outfile)
        AppSpec = 0
    if samp_infile:
        samp_infile = os.path.join(input_dir_path, samp_infile)
    measfile = os.path.join(output_dir_path, measfile)
    anisfile = os.path.join(output_dir_path, aniso_outfile)
    samp_outfile = os.path.join(output_dir_path, samp_outfile)
    site_outfile = os.path.join(output_dir_path, site_outfile)

    # set column names for MagIC 3
    spec_name_col = 'specimen'  #
    samp_name_col = 'sample'   #
    site_name_col = 'site'   #
    loc_name_col = 'location' #
    citation_col = 'citations'
    method_col = 'method_codes'
    site_description_col = 'description'
    expedition_col = 'expedition_name'
    instrument_col = 'instrument_codes'
    experiment_col = 'experiments'
    analyst_col = 'analysts'
    quality_col = 'quality'
    aniso_quality_col = 'result_quality'
    meas_standard_col = 'standard'
    meas_description_col = 'description'
    aniso_type_col = 'aniso_type'
    aniso_unit_col = 'aniso_s_unit'
    aniso_n_col = 'aniso_s_n_measurements'
    azimuth_col = 'azimuth'
    spec_volume_col = 'volume'
    samp_dip_col = 'dip'
    bed_dip_col = 'bed_dip'
    bed_dip_direction_col = 'bed_dip_direction'
    chi_vol_col = 'susc_chi_volume'
    aniso_sigma_col = 'aniso_s_sigma'
    aniso_unit_col = 'aniso_s_unit'
    aniso_tilt_corr_col = 'aniso_tilt_correction'
    meas_table_name = 'measurements'
    spec_table_name = 'specimens'
    samp_table_name = 'samples'
    site_table_name = 'sites'
    #
    meas_name_col = 'measurement'
    meas_time_col = 'timestamp'
    meas_ac_col = 'meas_field_ac'
    meas_temp_col = "meas_temp"

    # set column names for MagIC 2
    if data_model_num == 2:
        spec_name_col = 'er_specimen_name'
        samp_name_col = 'er_sample_name'
        site_name_col = 'er_site_name'
        loc_name_col = 'er_location_name'
        citation_col = 'er_citation_names'
        method_col = 'magic_method_codes'
        site_description_col = 'site_description'
        expedition_col = 'er_expedition_name'
        instrument_col = 'magic_instrument_codes'
        experiment_col = 'magic_experiment_names'
        analyst_col = 'er_analyst_mail_names'
        quality_col = 'measurement_flag'
        aniso_quality_col = 'anisotropy_flag'
        meas_standard_col = 'measurement_standard'
        meas_description_col = 'measurement_description'
        aniso_type_col = 'anisotropy_type'
        aniso_unit_col = 'anisotropy_unit'
        aniso_n_col = 'anisotropy_n'
        azimuth_col = 'sample_azimuth'
        spec_volume_col = 'specimen_volume'
        samp_dip_col = 'sample_dip'
        bed_dip_col = 'sample_bed_dip'
        bed_dip_direction_col = 'sample_bed_dip_direction'
        chi_vol_col = 'measurement_chi_volume'
        aniso_sigma_col = 'anisotropy_sigma'
        aniso_unit_col = 'anisotropy_unit'
        aniso_tilt_corr_col = 'anisotropy_tilt_correction'
        meas_table_name = 'magic_measurements'
        spec_table_name = 'er_specimens'
        samp_table_name = 'er_samples'
        site_table_name = 'er_sites'
        #
        meas_name_col = 'measurement_number'
        meas_time_col = 'measurement_date'
        meas_ac_col = 'measurement_lab_field_ac'
        meas_temp_col = "measurement_temp"

    # validate variables
    samp_con, Z, message = pmag.parse_samp_con(samp_con)
    if message:
        print(message)
        return False, message

    try:
        file_input = open(amsfile, 'r')
    except:
        print('Error opening file: ', amsfile)
        return False, 'Error opening file: {}'.format(amsfile)

    # parse file
    SpecRecs, speclist = [], []
    if AppSpec == 1:
        try:
            SpecRecs, filetype = pmag.magic_read(
                spec_infile)  # append new records to existing
            if len(SpecRecs) > 0:
                for spec in SpecRecs:
                    if spec[spec_name_col] not in speclist:
                        speclist.append(spec[spec_name_col])
        except IOError:
            print('trouble opening ', spec_infile)
    Data = file_input.readlines()
    file_input.close()
    samps = []
    if samp_infile:
        samps, file_type = pmag.magic_read(samp_infile)
        if file_type == 'samples':
            # pmag.find_samp_rec reads data model 2 column names
            samps = [pmag.map_magic.mapping(rec, pmag.map_magic.samp_magic3_2_magic2_map)
                     for rec in samps]
        SO_methods = []
        for rec in samps:
            if "magic_method_codes" in list(rec.keys()):
                methlist = rec["magic_method_codes"].replace(
                    " ", "").split(":")
                for meth in methlist:
                    if "SO" in meth and "SO-POM" not in meth and "SO-GT5" not in meth and "SO-ASC" not in meth and "SO-BAD" not in meth:
                        if meth not in SO_methods:
                            SO_methods.append(meth)
    #
        SO_priorities = pmag.set_priorities(SO_methods, ask)
    for line in Data:
        rec = line.split()
        if len(rec) > 0:
            AniRec, SpecRec, SampRec, SiteRec, MeasRec = {}, {}, {}, {}, {}
            specname = rec[0]
            if specnum != 0:
                sampname = specname[:-specnum]
            else:
                sampname = specname
            site = pmag.parse_site(sampname, samp_con, Z)
            AniRec[loc_name_col] = locname
            AniRec[citation_col] = "This study"
            AniRec[instrument_col] = inst
            method_codes = ['LP-X', 'AE-H', 'LP-AN-MS']
            # no colon in a data model 3 experiment name: specimens.experiments
            # is a colon-separated list
            AniRec[experiment_col] = specname + (":" if data_model_num == 2 else "_") + "LP-AN-MS"
            AniRec[analyst_col] = user
            AniRec[site_name_col] = site
            AniRec[samp_name_col] = sampname
            AniRec[spec_name_col] = specname
            labaz, labdip, bed_dip_direction, bed_dip = "", "", "", ""
            if azdip_infile:
                for key in list(AniRec.keys()):
                    SampRec[key] = AniRec[key]
                for oline in AzDipDat:  # look for exact match first
                    orec = oline.replace('\n', '').split()
                    if orec and orec[0].upper() == specname.upper():  # we have a match
                        labaz, labdip = pmag.orient(
                            float(orec[1]), float(orec[2]), or_con)
                        # assume dip to right of strike (right-hand rule)
                        bed_dip_direction = (float(orec[3]) + 90.) % 360.
                        bed_dip = float(orec[4])
                        break
                if labaz == "":  # found no exact match - now look at sample level
                    for oline in AzDipDat:
                        orec = oline.split()
                        if orec and orec[0].upper() == sampname.upper():  # we have a match
                            labaz, labdip = pmag.orient(
                                float(orec[1]), float(orec[2]), or_con)
                            # assume dip to right of strike (right-hand rule)
                            bed_dip_direction = (float(orec[3]) + 90.) % 360.
                            bed_dip = float(orec[4])
                            break
                if labaz == "":
                    # a sample whose name starts that of the specimen (NW002a for nw002a1, not A1 for A10)
                    names = [line.split()[0] for line in AzDipDat if line.strip()]
                    starts = [name for name in names if specname.upper().startswith(name.upper()) and
                              not (name[-1].isdigit() and specname[len(name)].isdigit())]
                    if starts:
                        name = max(starts, key=len)
                        orec = next(line.split() for line in AzDipDat if line.split()[:1] == [name])
                        labaz, labdip = pmag.orient(float(orec[1]), float(orec[2]), or_con)
                        bed_dip_direction = (float(orec[3]) + 90.) % 360.
                        bed_dip = float(orec[4])
                        print('specimen {} gets the orientation of {}'.format(specname, name))
                if labaz == "":
                    print('found no orientation data - will use specimen coordinates')
                    #raw_input("<return> to continue")
                else:
                    for key in list(AniRec.keys()):
                        SampRec[key] = AniRec[key]
                    SampRec[azimuth_col] = '%7.1f' % (labaz)
                    #SampRec[dip_col] = '%7.1f' % (labdip)
                    SampRec[samp_dip_col] = '%7.1f' % (labdip)
                    SampRec[bed_dip_direction_col] = '%7.1f' % (
                        bed_dip_direction)
                    SampRec[bed_dip_col] = '%7.1f' % (bed_dip)
                    SampRecs.append(SampRec)
            elif samp_infile:
                # the orientation from pmag.find_samp_rec, in data model 2 column names
                or_az_col, or_dip_col = 'sample_azimuth', 'sample_dip'
                or_bed_dip_direction_col, or_bed_dip_col = 'sample_bed_dip_direction', 'sample_bed_dip'
                redo, p = 1, 0
                orient = {}
                if len(SO_methods) == 1:
                    az_type = SO_methods[0]
                    orient = pmag.find_samp_rec(
                        AniRec[samp_name_col], samps, az_type)
                    if orient[or_az_col] != "":
                        method_codes.append(az_type)
                    else:
                        print("no orientation data for ",
                              AniRec[samp_name_col], labaz)
                        orient[or_az_col] = ""
                        orient[or_dip_col] = ""
                        orient[or_bed_dip_direction_col] = ""
                        orient[or_bed_dip_col] = ""
                        noorient = 1
                        method_codes.append("SO-NO")
                        redo = 0
                    redo = 0
                while redo == 1:
                    if p >= len(SO_priorities):
                        print("no orientation data for ",
                              AniRec[samp_name_col], labaz)
                        orient[or_az_col] = ""
                        orient[or_dip_col] = ""
                        orient[or_bed_dip_direction_col] = ""
                        orient[or_bed_dip_col] = ""
                        noorient = 1
                        method_codes.append("SO-NO")
                        redo = 0
                    else:
                        az_type = SO_methods[SO_methods.index(
                            SO_priorities[p])]
                        orient = pmag.find_samp_rec(
                            AniRec[samp_name_col], samps, az_type)
                        if orient[or_az_col] != "":
                            method_codes.append(az_type)
                            redo = 0
                        noorient = 0
                    p += 1
                if orient[or_az_col] != "" and orient[or_dip_col] != "":
                    labaz = float(orient[or_az_col])
                    labdip = float(orient[or_dip_col])
                if orient.get(or_bed_dip_direction_col, "") != "" and orient.get(or_bed_dip_col, "") != "":
                    bed_dip_direction = float(orient[or_bed_dip_direction_col])
                    bed_dip = float(orient[or_bed_dip_col])
                if labaz != "":
                    # keep the orientation for the samples table
                    for key in list(AniRec.keys()):
                        SampRec[key] = AniRec[key]
                    SampRec[azimuth_col] = '%7.1f' % (labaz)
                    SampRec[samp_dip_col] = '%7.1f' % (labdip)
                    if bed_dip != "":
                        SampRec[bed_dip_direction_col] = '%7.1f' % (bed_dip_direction)
                        SampRec[bed_dip_col] = '%7.1f' % (bed_dip)
                    SampRecs.append(SampRec)
            for key in list(AniRec.keys()):
                SpecRec[key] = AniRec[key]
            for key in list(AniRec.keys()):
                MeasRec[key] = AniRec[key]
            AniRec[aniso_type_col] = "AMS"
            AniRec[aniso_n_col] = "192"
            s1_val = rec[1]
            s2_val = rec[2]
            s3_val = rec[3]
            s4_val = rec[4]
            s5_val = rec[5]
            s6_val = rec[6]
            # a tensor of negative bulk susceptibility is written with its sign (trace -1),
            # one whose principal values have both signs in SI
            sign, tensor, s_unit, sign_note = _ams_tensor_sign(rec[1:7], rec[8])
            if sign != 1:
                s_format = '%.6e' if s_unit == 'SI' else '%12.10f'
                s1_val, s2_val, s3_val, s4_val, s5_val, s6_val = (s_format % v for v in tensor)
                if s_unit == 'SI':
                    rec[7] = '%.6e' % (float(rec[7]) * abs(sum(tensor[:3]) / sum(float(v) for v in rec[1:4])))
                AniRec['description'] = sign_note
                print('-W- {}: {}'.format(specname, sign_note))
            if data_model_num == 2:
                AniRec['anisotropy_s1'] = s1_val
                AniRec['anisotropy_s2'] = s2_val
                AniRec['anisotropy_s3'] = s3_val
                AniRec['anisotropy_s4'] = s4_val
                AniRec['anisotropy_s5'] = s5_val
                AniRec['anisotropy_s6'] = s6_val
            else:
                vals = [s1_val, s2_val, s3_val, s4_val, s5_val, s6_val]
                AniRec['aniso_s'] = ":".join([val.strip() for val in vals])
            AniRec[aniso_sigma_col] = rec[7]
            AniRec[aniso_tilt_corr_col] = '-1'
            AniRec[aniso_unit_col] = s_unit
            SpecRec[spec_volume_col] = '%8.3e' % (
                1e-6 * float(rec[12]))  # volume from cc to m^3
            MeasRec[quality_col] = 'g'  # good
            MeasRec[meas_standard_col] = 'u'  # unknown
            date = rec[14].split('/')
            if int(date[2]) > 80:
                date[2] = '19' + date[2]
            else:
                date[2] = '20' + date[2]
            datetime = date[2] + ':' + date[0] + ':' + date[1] + ":"
            datetime = datetime + rec[15]
            MeasRec[meas_name_col] = '1'
            MeasRec[meas_time_col] = datetime
            MeasRec[meas_ac_col] = '%8.3e' % (
                4 * np.pi * 1e-7 * float(rec[11]))  # convert from A/m to T
            MeasRec[meas_temp_col] = "300"  # assumed room T in kelvin
            MeasRec[chi_vol_col] = rec[8]
            MeasRec[meas_description_col] = 'Bulk measurement'
            MeasRec[method_col] = 'LP-X'
            # remove keys that aren't valid in MagIC 2.5
            if data_model_num == 2:
                for remove_key in ['magic_instrument_codes', 'magic_experiment_names']:
                    if remove_key in SpecRec:
                        val = SpecRec.pop(remove_key)
                #for remove_key in ['magic_experiment_name']:
                #    if remove_key in AniRec:
                #        AniRec.pop(remove_key)
                MeasRec['magic_experiment_name'] = AniRec.get('magic_experiment_names', '')
                if 'magic_experiment_names' in MeasRec:
                    MeasRec.pop('magic_experiment_names')
            else:
                MeasRec['experiment'] = AniRec.get('experiments', '')
                if 'experiments' in MeasRec:
                    MeasRec.pop('experiments')
            #
            if SpecRec[spec_name_col] not in speclist:  # add to list
                speclist.append(SpecRec[spec_name_col])
                SpecRecs.append(SpecRec)
            MeasRecs.append(MeasRec)
            AniRec[method_col] = ":".join(meth.strip() for meth in method_codes)
            AniRecs.append(AniRec)
            if labaz != "":  # have orientation info
                AniRecG, AniRecT = {}, {}
                for key in list(AniRec.keys()):
                    AniRecG[key] = AniRec[key]
                for key in list(AniRec.keys()):
                    AniRecT[key] = AniRec[key]
                sbar = []
                sbar.append(float(s1_val))
                sbar.append(float(s2_val))
                sbar.append(float(s3_val))
                sbar.append(float(s4_val))
                sbar.append(float(s5_val))
                sbar.append(float(s6_val))
                sbarg = pmag.dosgeo(sbar, labaz, labdip)
                if data_model_num == 2:
                    AniRecG["anisotropy_s1"] = '%12.10f' % (sbarg[0])
                    AniRecG["anisotropy_s2"] = '%12.10f' % (sbarg[1])
                    AniRecG["anisotropy_s3"] = '%12.10f' % (sbarg[2])
                    AniRecG["anisotropy_s4"] = '%12.10f' % (sbarg[3])
                    AniRecG["anisotropy_s5"] = '%12.10f' % (sbarg[4])
                    AniRecG["anisotropy_s6"] = '%12.10f' % (sbarg[5])
                else:
                    AniRecG['aniso_s'] = ":".join([str(a) for a in sbarg])
                AniRecG[aniso_tilt_corr_col] = '0'
                AniRecs.append(AniRecG)
                if bed_dip != "" and bed_dip != 0:  # have tilt correction
                    sbart = pmag.dostilt(sbarg, bed_dip_direction, bed_dip)
                    if data_model_num == 2:
                        AniRecT["anisotropy_s1"] = '%12.10f' % (sbart[0])
                        AniRecT["anisotropy_s2"] = '%12.10f' % (sbart[1])
                        AniRecT["anisotropy_s3"] = '%12.10f' % (sbart[2])
                        AniRecT["anisotropy_s4"] = '%12.10f' % (sbart[3])
                        AniRecT["anisotropy_s5"] = '%12.10f' % (sbart[4])
                        AniRecT["anisotropy_s6"] = '%12.10f' % (sbart[5])
                    else:
                        AniRecT['aniso_s'] = ":".join([str(a) for a in sbart])
                    AniRecT[aniso_tilt_corr_col] = '100'
                    AniRecs.append(AniRecT)

    # for MagIC 2, anisotropy records go in rmag_anisotropy
    if data_model_num == 2:
        pmag.magic_write(anisfile, AniRecs, 'rmag_anisotropy')
        print("anisotropy data saved in ", anisfile)
    # for MagIC 3, anisotropy records go in specimens
    else:
        full_SpecRecs = []
        # orientations read from the AZDIP file, by sample
        orient_recs = {}
        for rec in SampRecs:
            orient_recs.setdefault(rec[samp_name_col], rec)
        SampRecs = []
        SiteRecs = []
        spec_list = []
        samp_list = []
        site_list = []
        for rec in SpecRecs:
            full_SpecRecs.append(rec)
            spec_name = rec[spec_name_col]
            samp_name = rec.get(samp_name_col, '')
            site_name = rec.get(site_name_col, '')
            loc_name = rec.get(loc_name_col, '')
            if spec_name not in spec_list:
                ani_recs = pmag.get_dictitem(AniRecs, spec_name_col, spec_name, 'T')
                full_SpecRecs.extend(ani_recs)
                if (samp_name not in samp_list) and (samp_name):
                    samp_list.append(samp_name)
                    SampRec = {samp_name_col: samp_name, site_name_col: site_name}
                    if samp_name in orient_recs:
                        for key in [azimuth_col, samp_dip_col, bed_dip_direction_col, bed_dip_col]:
                            SampRec[key] = orient_recs[samp_name].get(key, '')
                    SampRecs.append(SampRec)
                    if (site_name not in site_list) and (site_name):
                        site_list.append(site_name)
                        SiteRecs.append({site_name_col: site_name, loc_name_col: loc_name})
        SampRecs, keys = pmag.fillkeys(SampRecs)
        # the site and location are in the samples and sites tables, and are not
        # columns of the specimens and measurements tables in data model 3
        for rec in full_SpecRecs:
            for key in [site_name_col, loc_name_col]:
                rec.pop(key, None)
        for rec in MeasRecs:
            for key in [samp_name_col, site_name_col, loc_name_col]:
                rec.pop(key, None)
        full_SpecRecs, keys = pmag.fillkeys(full_SpecRecs)
        SpecRecs = full_SpecRecs
        print('anisotropy data added to specimen records')
    if data_model_num == 3:
        # only the specimens of this file: those of a specimens file appended to keep their codes
        measured = set(rec.get(spec_name_col) for rec in MeasRecs)
        _fill_required_codes([rec for rec in SpecRecs if rec.get(spec_name_col) in measured],
                             SampRecs, MeasRecs)
    if AppSpec:
        pmag.magic_write(spec_infile, SpecRecs, spec_table_name)
        print('specimen information appended to {}'.format(spec_infile))
    else:
        pmag.magic_write(spec_outfile, SpecRecs, spec_table_name)
        print('specimen information written to new file: {}'.format(spec_outfile))
    pmag.magic_write(measfile, MeasRecs, meas_table_name)
    print('measurement data saved in ', measfile)
    if azdip_infile and data_model_num == 2:
        sampfile = os.path.join(output_dir_path, 'er_samples.txt')
        pmag.magic_write(sampfile, SampRecs, samp_table_name)
        print('sample data saved in ', sampfile)
    if data_model_num == 3:
        if samp_infile and os.path.realpath(samp_infile) == os.path.realpath(samp_outfile):
            print('-I- {} is the samples file read in; it is not overwritten'.format(samp_outfile))
        elif SampRecs:
            pmag.magic_write(samp_outfile, SampRecs, samp_table_name)
            print('sample data saved in ', samp_outfile)
        if SiteRecs:
            pmag.magic_write(site_outfile, SiteRecs, site_table_name)
    return True, measfile


### LDEO_magic conversion

# largest angle (degrees) between a direction of an LDEO file and the same direction rotated
# from another of its columns with the orientation found: the file gives directions to 0.1 degree
_LDEO_ORIENTATION_TOLERANCE = 0.25


def _ldeo_angles(directions_a, directions_b):
    """Angles in degrees between the rows [dec, inc] of two arrays."""
    a = pmag.dir2cart(np.column_stack([directions_a, np.ones(len(directions_a))]))
    b = pmag.dir2cart(np.column_stack([directions_b, np.ones(len(directions_b))]))
    return np.degrees(np.arccos(np.clip(np.sum(a * b, axis=1), -1, 1)))


def _ldeo_rotation_fit(rotate, source, target, first_angles, second_angles):
    """
    The two angles of a rotation (e.g. pmag.dogeo_V's azimuth and plunge) that
    carry the directions source into the directions target.

    A grid of the two angles is searched with up to six of the directions, the
    most different ones, and the best point is refined with all of them. The
    best rotation distinct from it (by more than 5 degrees) is refined too, so
    that a set of directions that more than one rotation reproduces can be
    recognised.

    Parameters
    ----------
    rotate : function of an array of rows [dec, inc, angle1, angle2] that
        returns arrays of the rotated declinations and inclinations
    source, target : arrays of rows [dec, inc]
    first_angles, second_angles : arrays of the grid values of the two angles

    Returns
    -------
    angle1, angle2, misfit, other_misfit : the angles, the largest angle
        between a rotated direction and its target, and the same for the best
        distinct rotation
    """
    from scipy.optimize import minimize

    source = np.asarray(source, dtype=float)
    target = np.asarray(target, dtype=float)
    # the most different directions, for the grid search
    chosen = [0]
    while len(chosen) < min(6, len(source)):
        separation = np.min([_ldeo_angles(source, np.repeat(source[[k]], len(source), axis=0))
                             for k in chosen], axis=0)
        chosen.append(int(np.argmax(separation)))
    grid_first, grid_second = [grid.ravel() for grid in np.meshgrid(first_angles, second_angles)]
    misfit = np.zeros(len(grid_first))
    for k in chosen:
        rotated = rotate(np.column_stack([np.full(len(grid_first), source[k, 0]),
                                          np.full(len(grid_first), source[k, 1]),
                                          grid_first, grid_second]))
        misfit = np.maximum(misfit, _ldeo_angles(np.column_stack(rotated),
                                                 np.repeat(target[[k]], len(grid_first), axis=0)))

    def largest_angle(angles):
        rotated = rotate(np.column_stack([source, np.full(len(source), angles[0]),
                                          np.full(len(source), angles[1])]))
        return np.max(_ldeo_angles(np.column_stack(rotated), target))

    def refine(k):
        result = minimize(largest_angle, [grid_first[k], grid_second[k]], method='Nelder-Mead',
                          options={'xatol': 1e-3, 'fatol': 1e-4})
        return result.x, largest_angle(result.x)

    # three fixed directions, whose images tell rotations apart
    axes = np.array([[0., 0.], [90., 0.], [0., 90.]])

    def images(first, second):
        rotated = rotate(np.column_stack([axes, np.full(3, first), np.full(3, second)]))
        return np.column_stack(rotated)

    best = int(np.argmin(misfit))
    (first, second), best_misfit = refine(best)
    best_images = images(first, second)
    distinct = np.ones(len(grid_first), dtype=bool)
    for axis in range(3):
        rotated = rotate(np.column_stack([np.full(len(grid_first), axes[axis, 0]),
                                          np.full(len(grid_first), axes[axis, 1]),
                                          grid_first, grid_second]))
        distinct &= _ldeo_angles(np.column_stack(rotated),
                                 np.repeat(best_images[[axis]], len(grid_first), axis=0)) > 5
    other_misfit = np.inf
    if distinct.any():
        other = int(np.flatnonzero(distinct)[np.argmin(misfit[distinct])])
        other_angles, other_misfit = refine(other)
        if np.max(_ldeo_angles(images(*other_angles), best_images)) <= 5:
            other_misfit = np.inf
    return first % 360, second, best_misfit, other_misfit


def _ldeo_orientations(directions, SpecRecs, SampRecs):
    """
    Writes to the samples records of an LDEO file the orientation and bedding
    that its geographic (GDECL, GINCL) and tilt-corrected (BDECL, BINCL)
    directions imply.

    Parameters
    ----------
    directions : dict of specimen name to a list of rows
        [CDECL, CINCL, GDECL, GINCL, BDECL, BINCL], one per step
    SpecRecs : list of specimen records (specimen, sample)
    SampRecs : list of sample records, given azimuth, dip, bed_dip_direction
        and bed_dip where the directions imply them
    """
    tolerance = _LDEO_ORIENTATION_TOLERANCE
    orientations = {}
    unoriented, not_found = [], []
    for specimen, rows in directions.items():
        rows = np.array(rows, dtype=float)
        specimen_dirs, geographic, tilted = rows[:, 0:2], rows[:, 2:4], rows[:, 4:6]
        if np.max(_ldeo_angles(specimen_dirs, geographic)) <= tolerance:
            unoriented.append(specimen)
            continue
        azimuth, dip, misfit, other_misfit = _ldeo_rotation_fit(
            pmag.dogeo_V, specimen_dirs, geographic, np.arange(0., 360., 2.), np.arange(-180., 180., 2.))
        if misfit > tolerance or other_misfit <= tolerance:
            not_found.append(specimen)
            continue
        orientation = {'azimuth': azimuth, 'dip': dip}
        if np.max(_ldeo_angles(geographic, tilted)) > tolerance:
            dip_direction, bed_dip, misfit, other_misfit = _ldeo_rotation_fit(
                pmag.dotilt_V, geographic, tilted, np.arange(0., 360., 2.), np.arange(0., 182., 2.))
            if misfit <= tolerance and other_misfit > tolerance:
                orientation.update({'bed_dip_direction': dip_direction, 'bed_dip': bed_dip})
            else:
                not_found.append(specimen + " (bedding)")
        orientations[specimen] = orientation
    sample_of = {rec['specimen']: rec['sample'] for rec in SpecRecs}
    by_sample = {}
    for specimen, orientation in orientations.items():
        by_sample.setdefault(sample_of.get(specimen), []).append(orientation)
    disagree = []
    for rec in SampRecs:
        found = by_sample.get(rec['sample'])
        if not found:
            continue
        first = found[0]
        same = all(abs((other['azimuth'] - first['azimuth'] + 180) % 360 - 180) <= 0.5
                   and abs(other['dip'] - first['dip']) <= 0.5
                   and set(other) == set(first) for other in found[1:])
        if not same:
            disagree.append(rec['sample'])
            continue
        rec['azimuth'] = '%.1f' % first['azimuth']
        rec['dip'] = '%.1f' % first['dip']
        if 'bed_dip' in first:
            rec['bed_dip_direction'] = '%.1f' % first['bed_dip_direction']
            rec['bed_dip'] = '%.1f' % first['bed_dip']
        rec['description'] = 'orientation from the geographic and tilt-corrected directions of the file'
    if unoriented and not orientations:
        print("-I- the geographic directions of the file are its specimen directions: "
              "no orientation is written")
    if not_found:
        print("-W- no single orientation reproduces the geographic or tilt-corrected directions of "
              "{} specimen(s), which get none: {}".format(len(not_found), ", ".join(not_found[:10])))
    if disagree:
        print("-W- the specimens of {} sample(s) imply different orientations, so the samples get "
              "none: {}".format(len(disagree), ", ".join(disagree[:10])))


def ldeo(magfile, dir_path=".", input_dir_path="",
         meas_file="measurements.txt", spec_file="specimens.txt",
         samp_file="samples.txt", site_file="sites.txt", loc_file="locations.txt",
         specnum=0, samp_con="1", location="unknown", codelist="",
         coil="", arm_labfield=50e-6, trm_peakT=873., peakfield=0,
         labfield=0, phi=None, theta=None, mass_or_vol="v", noave=0,
         intensity_units="1e-4 emu"):
    """
    converts Lamont Doherty Earth Observatory measurement files to MagIC data base model 3.0

    Parameters
    _________
    magfile : input measurement file
    dir_path : output directory path, default "."
    input_dir_path : input file directory IF different from dir_path, default ""
    meas_file : output file measurement file name, default "measurements.txt"
    spec_file : output file specimen file name, default "specimens.txt"
    samp_file : output file sample file name, default "samples.txt"
    site_file : output file site file name, default "sites.txt"
    loc_file : output file location file name, default "locations.txt"
    specnum : number of terminal characters distinguishing specimen from sample, default 0
    samp_con :  sample/site naming convention, default "1"
            "1" XXXXY: where XXXX is an arbitr[ary length site designation and Y
                is the single character sample designation.  e.g., TG001a is the
                first sample from site TG001.    [default]
            "2" XXXX-YY: YY sample from site XXXX (XXX, YY of arbitrary length)
            "3" XXXX.YY: YY sample from site XXXX (XXX, YY of arbitrary length)
            "4-Z" XXXX[YYY]:  YYY is sample designation with Z characters from site XXX
            "5" site name same as sample
            "6" site is entered under a separate column NOT CURRENTLY SUPPORTED
            "7-Z" [XXXX]YYY:  XXXX is site designation with Z characters with sample name XXXXYYYY
            NB: all others you will have to customize your self
                 or e-mail ltauxe@ucsd.edu for help.

            "8" synthetic - has no site name
            "9" ODP naming convention

    codelist : colon delimited string of lab protocols (e.g., codelist="AF"), required
        AF:  af demag
        T: thermal including thellier but not trm acquisition
        S: Shaw method
        I: IRM (acquisition)
        N: NRM only
        TRM: trm acquisition
        ANI: anisotropy experiment
        D: double AF demag
        G: triple AF demag (GRM protocol)
    coil : 1,2, or 3 unist of IRM field in volts using ASC coil #1,2 or 3, default ""
    arm_labfield : dc field for ARM in tesla, default 50e-6
    peakfield : peak af field for ARM in tesla, default 0
    trm_peakT : peak temperature for TRM in kelvin, default 873.
    labfield : lab field in microtesla for TRM, default 0
    phi, theta : direction of lab field in specimen coordinates; default None, inferred
        from the data (the mean direction of the pTRMs gained at the in-field steps, the
        nearest coordinate axis when within 15 degrees of it) with a warning, and left blank
        when it cannot be
    mass_or_vol : is the parameter in the file mass 'm' or volume 'v', default "v"
    noave : boolean, if False, average replicates, default False
    intensity_units : unit of the J column, default "1e-4 emu"
        The format defines J as the total moment in 10^-4 emu. Files can hold
        other values in it, e.g. section-half magnetizations exported from
        the IODP database in A/m. A moment ("1e-4 emu", "emu" or "Am^2") is
        written to magn_moment (Am^2), a magnetization ("A/m" or "emu/cc")
        to magn_volume (A/m).

    Returns
    --------
    type - Tuple : (True or False indicating if conversion was successful, meas_file name written)

    Effects
    _______
    creates MagIC formatted tables

    Info
    ----
    The orientation of each sample is found from the file itself: the
    azimuth and dip of the x direction (as in pmag.dogeo) that rotate the
    specimen directions (CDECL, CINCL) of every step of its specimens into
    their geographic directions (GDECL, GINCL), and the bedding dip direction
    and dip (as in pmag.dotilt) that rotate those into the tilt-corrected
    directions (BDECL, BINCL). They are written when they reproduce every step
    within 0.25 degrees (the file gives directions to 0.1 degree) and no
    other orientation does. A file whose geographic directions equal its
    specimen directions (e.g. IODP cores, which are not oriented) gives no
    orientation, and tilt-corrected directions equal to the geographic ones
    give no bedding.
    """
    # initialize some stuff
    dec = [315, 225, 180, 135, 45, 90, 270, 270, 270, 90, 180, 180, 0, 0, 0]
    inc = [0, 0, 0, 0, 0, -45, -45, 0, 45, 45, 45, -45, -90, -45, 45]
    tdec = [0, 90, 0, 180, 270, 0, 0, 90, 0]
    tinc = [0, 0, 90, 0, 0, -90, 0, 0, 90]
    demag = "N"
    trm = 0
    irm = 0

    # format/organize variables
    input_dir_path, output_dir_path = pmag.fix_directories(input_dir_path, dir_path)
    labfield = float(labfield) * 1e-6  # microtesla to tesla
    # not given: written as nan and inferred from the data
    infer_direction = phi in (None, "") or theta in (None, "")
    phi = np.nan if infer_direction else float(phi)
    theta = np.nan if infer_direction else float(theta)
    specnum = - int(specnum)

    if magfile:
        try:
            fname = pmag.resolve_file_name(magfile, input_dir_path)
            infile = open(fname, 'r')
        except IOError:
            print("bad mag file name")
            return False, "bad mag file name"
    else:
        print("mag_file field is required option")
        return False, "mag_file field is required option"

    # the column and factor that convert J to MagIC units
    intensity_conversions = {"1e-4 emu": ("magn_moment", 1e-7),
                             "emu": ("magn_moment", 1e-3),
                             "Am^2": ("magn_moment", 1.),
                             "A/m": ("magn_volume", 1.),
                             "emu/cc": ("magn_volume", 1e3)}
    if intensity_units not in intensity_conversions:
        message = "intensity_units must be one of " + \
            ", ".join(intensity_conversions)
        print(message)
        return False, message
    intensity_column, intensity_factor = intensity_conversions[intensity_units]

    samp_con = str(samp_con)
    samp_con, Z, message = pmag.parse_samp_con(samp_con)
    if message:
        print(message)
        return False, message

    if not codelist:
        # the file does not say what its steps are; without a codelist every step would be
        # read as an NRM and averaged into one
        print("-E- codelist is required (e.g. codelist='AF' or 'T')")
        return False, "codelist is required (e.g. codelist='AF' or 'T')"
    codes = codelist.split(':')
    if "AF" in codes:
        demag = 'AF'
        if not labfield:
            methcode = "LT-AF-Z"
        if labfield:
            methcode = "LT-AF-I"
    if "T" in codes:
        demag = "T"
        if not labfield:
            methcode = "LT-T-Z"
        if labfield:
            methcode = "LT-T-I"
    if "I" in codes:
        methcode = "LP-IRM"
        irmunits = "mT"
    if "S" in codes:
        demag = "S"
        methcode = "LP-PI-TRM:LP-PI-ALT-AFARM"
        trm_labfield = labfield
        # should use arm_labfield and trm_peakT as well, but these values are currently never asked for
    if "G" in codes:
        methcode = "LT-AF-G"
    if "D" in codes:
        methcode = "LT-AF-D"
    if "TRM" in codes:
        demag = "T"
        trm = 1

    if coil:
        methcode = "LP-IRM"
        irmunits = "V"
        if coil not in ["1", "2", "3"]:
            print('not a valid coil specification')
            return False, 'not a valid coil specification'

    if demag == "T" and "ANI" in codes:
        methcode = "LP-AN-TRM"
    if demag not in ("AF", "T") and (codes != ["N"] or coil):
        # only AF and T (or TRM) steps are read: any other file would be averaged into one NRM
        message = "codelist {} has no step type the LDEO converter reads (AF, T, TRM or N)".format(codelist)
        print("-E- " + message)
        return False, message
    if demag == "AF" and "ANI" in codes:
        # the AARM branch below reads a position code from the treatment that is never
        # parsed (it raised a NameError), and the LDEO coding of AARM positions is not
        # documented
        message = "AF anisotropy (AARM) files are not supported by the LDEO converter"
        print("-E- " + message)
        return False, message
    MeasRecs, SpecRecs, SampRecs, SiteRecs, LocRecs = [], [], [], [], []
    version_num = pmag.get_version()
    # find start of data:
    DIspec = []
    Data = infile.readlines()
    infile.close()
    # An LDEO file starts with a title line (any text, often the file name),
    # a line with LAT: and LON:, the column heading (ID TREAT I CD J ...) and a
    # line of underscores. Data are read from the lines after the heading, so
    # that a title of several words is not read as a measurement. A file
    # without the heading line is read from its first line.
    lat, lon = "", ""
    header_lines = [k for k in range(len(Data))
                    if Data[k].split() and Data[k].split()[0].upper() == "ID"]
    first_data = header_lines[0] + 1 if header_lines else 0
    for k in range(first_data):
        rec = Data[k].split()
        if len(rec) > 3 and rec[0].upper() == "LAT:":
            lat, lon = rec[1], rec[3]
    # names already given a record, so that each line is checked in constant time
    seen = {'specimen': set(), 'sample': set(), 'site': set(), 'location': set()}
    # the specimen, geographic and tilt-corrected directions of each step of each specimen
    directions = {}
    for k in range(first_data, len(Data)):
        rec = Data[k].split()
        if len(rec) <= 2:
            continue
        if rec[0].upper() == "LAT:" and len(rec) > 3:
            lat, lon = rec[1], rec[3]
            continue
        elif rec[0].upper() == "ID":
            continue
        MeasRec, SpecRec, SampRec, SiteRec, LocRec = {}, {}, {}, {}, {}
        specimen = rec[0]
        if specnum != 0:
            sample = specimen[:specnum]
        else:
            sample = specimen
        site = pmag.parse_site(sample, samp_con, Z)
        if mass_or_vol == 'v':
            volume = float(rec[12])
            if volume > 0:
                # convert to SI (assume Bartington, 10-5 SI)
                susc_chi_volume = '%10.3e' % (float(rec[11])*1e-5 / volume)
            else:
                # convert to SI (assume Bartington, 10-5 SI)
                susc_chi_volume = '%10.3e' % (float(rec[11])*1e-5)
        else:
            mass = float(rec[12])
            if mass > 0:
                # convert to SI (assume Bartington, 10-5 SI)
                susc_chi_mass = '%10.3e' % (
                    float(rec[11])*1e-5 / mass)
            else:
                # convert to SI (assume Bartington, 10-5 SI)
                susc_chi_mass = '%10.3e' % (float(rec[11])*1e-5)
        # print((specimen,sample,site,samp_con,Z))

        try:
            directions.setdefault(specimen, []).append([float(value) for value in rec[5:11]])
        except (ValueError, IndexError):
            pass

        # fill tables besides measurements
        if specimen != "" and specimen not in seen['specimen']:
            seen['specimen'].add(specimen)
            SpecRec['specimen'] = specimen
            SpecRec['sample'] = sample
            # SUSC and M/V of 0 mean not measured: leave them blank
            if mass_or_vol == 'v':
                if float(rec[11]) != 0:
                    SpecRec["susc_chi_volume"] = susc_chi_volume
                if volume > 0:
                    SpecRec["volume"] = volume
            else:
                if float(rec[11]) != 0:
                    SpecRec["susc_chi_mass"] = susc_chi_mass
                if mass > 0:
                    SpecRec["weight"] = mass
            SpecRecs.append(SpecRec)
        if sample != "" and sample not in seen['sample']:
            seen['sample'].add(sample)
            SampRec['sample'] = sample
            SampRec['site'] = site
            SampRecs.append(SampRec)
        if site != "" and site not in seen['site']:
            seen['site'].add(site)
            SiteRec['site'] = site
            SiteRec['location'] = location
            SiteRec['lat'] = lat
            SiteRec['lon'] = lon
            SiteRecs.append(SiteRec)
        if location != "" and location not in seen['location']:
            seen['location'].add(location)
            LocRec['location'] = location
            LocRec['lat_n'] = lat
            LocRec['lon_e'] = lon
            LocRec['lat_s'] = lat
            LocRec['lon_w'] = lon
            LocRecs.append(LocRec)

        # fill measurements
        # SUSC 0 means not measured: a susceptibility on a row makes measurements_methods3 add
        # LP-X, and pmag.find_dmag_rec and Demag GUI then leave the step out
        if float(rec[11]) != 0:
            if mass_or_vol == 'v':
                MeasRec["susc_chi_volume"] = susc_chi_volume
            else:
                MeasRec["susc_chi_mass"] = susc_chi_mass
        MeasRec["treat_temp"] = '%8.3e' % (273)  # room temp in kelvin
        MeasRec["meas_temp"] = '%8.3e' % (273)  # room temp in kelvin
        MeasRec["treat_ac_field"] = '0'
        MeasRec["treat_dc_field"] = '0'
        MeasRec["treat_dc_field_phi"] = '0'
        MeasRec["treat_dc_field_theta"] = '0'
        meas_type = "LT-NO"
        MeasRec["quality"] = 'g'
        MeasRec["standard"] = 'u'
        MeasRec["treat_step_num"] = 0
        MeasRec["specimen"] = specimen
#        if mass_or_vol=='v': MeasRec["susc_chi_volume"]=susc_chi_volume
#        else: MeasRec["susc_chi_mass"]=susc_chi_mass
        try:
            float(rec[3])
            MeasRec["dir_csd"] = rec[3]
        except ValueError:
            MeasRec["dir_csd"] = ''
        # all the digits of J (e.g. 0.17758), not three decimals of a mantissa
        MeasRec[intensity_column] = '%.10g' % (float(rec[4]) * intensity_factor)
        MeasRec["dir_dec"] = rec[5]
        MeasRec["dir_inc"] = rec[6]
        MeasRec["citations"] = "This study"
        if demag == "AF":
            if methcode != "LP-AN-ARM":
                MeasRec["treat_ac_field"] = '%8.3e' % (
                    float(rec[1])*1e-3)  # peak field in tesla
                meas_type = "LT-AF-Z"
                MeasRec["treat_dc_field"] = '0'
            else:  # AARM experiment
                if treat[1][0] == '0':
                    meas_type = "LT-AF-Z"
                    MeasRec["treat_ac_field"] = '%8.3e' % (
                        peakfield)  # peak field in tesla
                else:
                    meas_type = "LT-AF-I"
                    ipos = int(treat[0])-1
                    MeasRec["treat_dc_field_phi"] = '%7.1f' % (dec[ipos])
                    MeasRec["treat_dc_field_theta"] = '%7.1f' % (inc[ipos])
                    MeasRec["treat_dc_field"] = '%8.3e' % (labfield)
                    MeasRec["treat_ac_field"] = '%8.3e' % (
                        peakfield)  # peak field in tesla
        elif demag == "T":
            if rec[1][0] == ".":
                rec[1] = "0"+rec[1]
            treat = rec[1].split('.')
            if len(treat) == 1:
                treat.append('0')
            MeasRec["treat_temp"] = '%8.3e' % (
                float(rec[1])+273.)  # temp in kelvin
            meas_type = "LT-T-Z"
            MeasRec["treat_temp"] = '%8.3e' % (
                float(treat[0])+273.)  # temp in kelvin
            if trm == 0:  # demag=T and not trmaq
                if treat[1][0] == '0':
                    meas_type = "LT-T-Z"
                else:
                    # labfield in tesla (convert from microT)
                    MeasRec["treat_dc_field"] = '%8.3e' % (labfield)
                    MeasRec["treat_dc_field_phi"] = '%7.1f' % (
                        phi)  # labfield phi
                    MeasRec["treat_dc_field_theta"] = '%7.1f' % (
                        theta)  # labfield theta
                    if treat[1][0] == '1':
                        meas_type = "LT-T-I"  # in-field thermal step
                    if treat[1][0] == '2':
                        meas_type = "LT-PTRM-I"  # pTRM check
                        pTRM = 1
                    if treat[1][0] == '3':
                        # this is a zero field step
                        MeasRec["treat_dc_field"] = '0'
                        meas_type = "LT-PTRM-MD"  # pTRM tail check
            else:
                meas_type = "LT-T-I"  # trm acquisition experiment
        MeasRec['method_codes'] = meas_type
        MeasRecs.append(MeasRec)
    _ldeo_orientations(directions, SpecRecs, SampRecs)
    # need to add these
    meas_file = pmag.resolve_file_name(meas_file, output_dir_path)
    spec_file = pmag.resolve_file_name(spec_file, output_dir_path)
    samp_file = pmag.resolve_file_name(samp_file, output_dir_path)
    site_file = pmag.resolve_file_name(site_file, output_dir_path)
    loc_file = pmag.resolve_file_name(loc_file, output_dir_path)

    con = cb.Contribution(output_dir_path, read_tables=[])

    if infer_direction:
        _fill_lab_field_direction(MeasRecs, os.path.basename(magfile), fallback='')
    MeasOuts = pmag.measurements_methods3(MeasRecs, noave)
    _fill_required_codes(SpecRecs, SampRecs, MeasOuts)
    con.add_magic_table_from_data(dtype='specimens', data=SpecRecs)
    con.add_magic_table_from_data(dtype='samples', data=SampRecs)
    con.add_magic_table_from_data(dtype='sites', data=SiteRecs)
    con.add_magic_table_from_data(dtype='locations', data=LocRecs)
    con.add_magic_table_from_data(dtype='measurements', data=MeasOuts)

    con.tables['specimens'].write_magic_file(custom_name=spec_file)
    con.tables['samples'].write_magic_file(custom_name=samp_file)
    con.tables['sites'].write_magic_file(custom_name=site_file)
    con.tables['locations'].write_magic_file(custom_name=loc_file)
    con.tables['measurements'].write_magic_file(custom_name=meas_file)

    return True, meas_file


## LIVDB conversion

# the protocol of a modified Shaw experiment (Rolph and Shaw, 1985; Tsunakawa and Shaw, 1994)
_LIVDB_SHAW_PROTOCOLS = "LP-PI-TRM:LP-PI-ALT-AFARM"

def _livdb_day_first(dates):
    """
    Order of day and month in a set of dates separated by / or -.

    Returns
    -------
    bool or None
        True or False if a number from 13 to 31 settles the order for all of
        them, None if none does or if they contradict each other
    """
    numbers = [re.match(r"(\d{1,2})[-/](\d{1,2})[-/]\d{4}$", date) for date in dates]
    day_first = any(12 < int(match[1]) <= 31 for match in numbers if match)
    month_first = any(12 < int(match[2]) <= 31 for match in numbers if match)
    return day_first if day_first != month_first else None


def _livdb_timestamp(date, hour, day_first=False):
    """
    ISO 8601 timestamp of a LIVDB date and time, or None if they cannot be read.
    """
    day_month = "%d/%m/%Y" if day_first else "%m/%d/%Y"
    for time_format in ("%H:%M:%S", "%H:%M", "%I:%M:%S %p", "%I:%M %p"):
        try:
            stamp = datetime.datetime.strptime(date.replace("-", "/") + " " + hour,
                                               day_month + " " + time_format)
        except ValueError:
            continue
        return stamp.strftime("%Y-%m-%dT%H:%M:%S")
    return None


def livdb(input_dir_path, output_dir_path=".", meas_out="measurements.txt",
          spec_out="specimens.txt", samp_out="samples.txt",
          site_out="sites.txt", loc_out="locations.txt",
          samp_name_con='sample=specimen', samp_num_chars=0,
          site_name_con='site=sample', site_num_chars=0, location_name="", data_model_num=3):

    """

    Search input directory for Livdb .csv or .livdb files
    and convert them to MagIC format.
    Input directory should contain only input files for one location.

    Parameters
    ----------
    input_dir_path : str
        input directory with .csv or .livdb files to import
    output_dir_path : str
        directory to output files, default "."
    meas_out : str
        output measurement file name, default "measurements.txt"
    spec_out : str
        output specimen file name, default "specimens.txt"
    samp_out: str
        output sample file name, default "samples.txt"
    site_out : str
        output site file name, default "sites.txt"
    loc_out : str
        output location file name, default "locations.txt"
    samp_name_con : str
        specimen --> sample naming convention, default 'sample=specimen'
        options: {1: 'sample=specimen', 2: 'no. of terminate characters', 3: 'character delimited'}
    samp_num_chars : int or str
        if using 'no. of terminate characters' or 'character delimited',
        provide the number of characters or the character delimiter
    site_name_con : str
        sample --> site naming convention, default 'site=sample'
        options: {1: 'site=sample', 2: 'no. of terminate characters', 3: 'character delimited'}
    site_num_chars : int or str
        if using 'no. of terminate characters' or 'character delimited',
        provide the number of characters or the character delimiter
    locname : str
        location name, default ""
    data_model_num : int
        MagIC data model 2 or 3, default 3

    Returns
    --------
    type - Tuple : (True or False indicating if conversion was successful, file name written)


    Orientation
    -----------
    The header gives the orientation of the specimen as Sample Dec and Sample
    Dip. They are read as the azimuth of the specimen's x direction + 90 and
    the dip of the core (MagIC dip + 90), so that the specimens table gets
    azimuth = Sample Dec - 90 and dip = Sample Dip - 90, with a warning. This
    convention is not documented for the format; it is the one of the files
    of Lloyd et al. (2026, Science Advances), where it reproduces the
    orientations of the same specimens in Paleomagnetism.org (Utrecht)
    files. Sample Dip 99 or Sample Dec 999 (not given) leave both blank.

    Input file format
    -----------------
    # --------------------------------------
    # Read the file
    #
    # Livdb Database structure
    #
    # HEADER:
    # 1) First line is the header.
    #    The header includes 19 fields delimited by comma (',')
    #    Notice: space is not a delimiter !
    #    In the list below the delimiter is not used, and the conversion script assumes comma delimited file
    #
    # Header fields:
    # Sample code (string): (delimiter = space+)
    # Sample Dip (degrees): (delimiter = space)
    # Sample Dec (degrees): (delimiter = space)
    # Height (meters): (delimiter = space)
    # Position (no units): (delimiter = space)
    # Thickness (meters): (delimiter = space)
    # Unit Dip (aka tilt) (degrees): (delimiter = space)
    # Unit Dip Direction (aka Direction) (degrees): (delimiter = space)
    # Site Latitude (decimal degrees): (delimiter = space)
    # Site Longitude (decimal degrees): (delimiter = space)
    # Experiment Type (string): (delimiter = |)
    # Name of measurer (string): (delimiter = |)
    # Magnetometer name  (string): (delimiter = |)
    # Demagnetiser name  (string): (delimiter = |)
    # Specimen/Experiment Comment  (string): (delimiter = |)
    # Database version (integer): (delimiter = |)
    # Conversion Version (string): (delimiter = |)
    # Sample Volume (cc): (delimiter = |)
    # Sample Density  (kg/m^3): (delimiter = |)
    #
    #
    # BODY:
    # 1) Body includes 22 fields delimited by comma (',')
    # 2) Body ends with an "END" statement
    #
    # Body fields:
    # Treatment (aka field) (mT / deg C / 10-2 W): (delimiter = space)
    # Microwave Power (W) : (delimiter = space)
    # Microwave Time (s) : (delimiter = space)
    # X (nAm^2): (delimiter = space)
    # Y (nAm^2): (delimiter = space)
    # Z (nAm^2): (delimiter = space)
    # Mass g: (delimiter = space)
    # Applied field intensity (micro_T): (delimiter = space)
    # Applied field Dec (degrees): (delimiter = space)
    # Applied Field Inc (degrees): (delimiter = space)
    # Measurement Date (MM-DD-YYYY) or (MM/DD/YYYY) (delimiter = |)
    #       read as DD/MM/YYYY for a specimen (or file) with days above 12 in that place
    # Measurement Time (HH:MM:SS, or HH:MM:SS AM/PM) (delimiter = |)
    # Measurement Remark (string) (delimiter = |)
    # Step Number (integer) (delimiter = |)
    # Step Type (string) (Z/I/P/T/O/NRM) (delimiter = |)
    # Tristan Gain (integer) (delimiter = |)
    # Microwave Power Integral (W.s) (delimiter = |)
    # JR6 Error(percent %) (delimiter = |)
    # FiT Smm (?) (delimiter = |)
    # Utrecht Error (percent %) (delimiter = |)
    # AF Demag/Remag Peak Field (mT) (delimiter = |)
    # TH Demag/Remag Peak Temperature (deg C) (delimiter = |)
    # -------------------------------------------------------------

    # --------------------------------------
    # Important assumptions:
    # (1) The program checks if the same treatment appears more than once (a measurement is repeated twice).
    #       If yes, then it takes only the second one and ignores the first.
    # (2) –99 and 999 are codes for N/A
    # (3) The "treatment step" for Thermal Thellier experiment is taken from the "TH Demag/Remag Peak Temperature"
    # (4) The "treatment step" for Microwave Thellier experiment is taken from the "Step Number"
    # (5) As there might be contradiction between the expected treatment (i.e. Z,I,P,T,A assumed by the experiment type)
    #       and "Step Type" field due to typos or old file formats:
    #       The program concludes the expected treatment from the following:
    #       ("Experiment Type) + ("Step Number" or "TH Demag/Remag Peak Temperature") + (the order of the measurements).
    #       The conversion script will spit out a WARNING message in a case of contradiction.
    #       Where LIVDB wrote the step into the "Measurement Remark" ("2P: Thellier:2:2::"), or the "Step Type" is
    #       empty, the step number and type are taken from the remark: in some files their own fields are empty, or
    #       are those of other lines. The microwave power integral next to them is then left out for the experiment.
    # (6) If the program finds AF demagnetization before the infield to zerofield steps:
    #       then assumes that this is an AFD step domne before the experiment.
    # (7) The program ignores microwave fields (aka field,Microwave Power,Microwave Time) in Thermal experiments. And these fields will not be converted
    #     to MagIC.
    # (8) NRM step: NRM step is regonized either by "Applied field intensity"=0 and "Applied field Dec" =0 and "Applied Field Inc"=0
    #               or if "Step Type" = NRM
    #
    #
    #
    # -------------------------------------------------------------

    # --------------------------------------
    # Script was tested on the following protocols:
    # TH-PI-IZZI+ [November 2013, rshaar]
    # MW-PI-C++ [November 2013, rshaar]
    # MW-PI-IZZI+ ]November 2013, rshaar]
    # AF-D with the stages of a modified Shaw experiment named in the remarks (NRM0, ACQ0, ARM0, TRM1, ARM1,
    # TRM2, ARM2), coded LP-PI-TRM:LP-PI-ALT-AFARM; the temperature and field of the TRM are read
    # from the comment of the header ("10uT at 600C")
    #
    # Other protocols should be tested before use.
    #
    #
    #
    # -------------------------------------------------------------
    """

    def get_sample_name(specimen, sample_naming_convention):
        """
        Parse out sample name from specimen name and naming convention
        """
        specimen = specimen.strip()
        if sample_naming_convention[0] == "sample=specimen":
            sample = specimen
        elif sample_naming_convention[0] == "no. of terminate characters":
            n = - int(sample_naming_convention[1])
            sample = specimen[:n]
        elif sample_naming_convention[0] == "character delimited":
            d = sample_naming_convention[1]
            sample_splitted = specimen.split(d)
            if len(sample_splitted) == 1:
                sample = sample_splitted[0]
            else:
                sample = d.join(sample_splitted[:-1])
        return sample

    def get_site_name(sample, site_naming_convention):
        """
        Parse out site name from sample name and naming convention
        """
        sample = sample.strip()
        if site_naming_convention[0] == "site=sample":
            site = sample
        elif site_naming_convention[0] == "no. of terminate characters":
            n = int(site_naming_convention[1])*-1
            site = sample[:n]
        elif site_naming_convention[0] == "character delimited":
            d = site_naming_convention[1]
            site_splitted = sample.split(d)
            if len(site_splitted) == 1:
                site = site_splitted[0]
            else:
                site = d.join(site_splitted[:-1])

        return site


    if data_model_num == 2:
        loc_col = "er_location_name"
        site_col = "er_site_name"
        samp_col = "er_sample_name"
        spec_col = "er_specimen_name"
        citation_col = "er_citation_names"
        analyst_col = "er_analyst_mail_names"
        instrument_col = "magic_instrument_codes"
        quality_col = "measurement_flag"
        standard_col = "measurement_standard"
        step_col = "measurement_number"
        experiment_col = "magic_experiment_name"
        methods_col = "magic_method_codes"
        dec_col = "measurement_dec"
        inc_col = "measurement_inc"
        moment_col = "measurement_magn_moment"
        meas_temp_col = "measurement_temp"
        dc_field_col = "treatment_dc_field"
        dc_field_phi_col = "treatment_dc_field_phi"
        dc_field_theta_col = "treatment_dc_field_theta"
        mw_power_col = "treatment_mw_power"
        mw_time_col = "treatment_mw_time"
        mw_integral_col = "treatment_mw_integral"
        meas_descr_col = "measurement_description"
        treat_temp_col = "treatment_temp"
        ac_field_col = "treatment_ac_field"
        spec_type_col = "specimen_type"
        spec_lithology_col = "specimen_lithology"
        spec_class_col = "specimen_class"
        spec_dip_col = "specimen_dip"
        spec_azimuth_col = "specimen_azimuth"
        spec_height_col = "specimen_height"
        spec_descr_col = "specimen_description"
        spec_vol_col = "specimen_volume"
        spec_density_col = "specimen_density"
        date_col = "measurement_date"
        if meas_out == "measurements.txt":
            meas_out = "magic_measurements.txt"
        if spec_out == "specimens.txt":
            spec_out = "er_specimens.txt"
        meas_type = "magic_measurements"
        spec_type = "er_specimens"
    else:
        loc_col = "location"
        site_col = "site"
        samp_col = "sample"
        spec_col = "specimen"
        citation_col = "citations"
        analyst_col = "analysts"
        instrument_col = "instrument_codes"
        quality_col = "quality"
        standard_col = "standard"
        step_col = "treat_step_num"
        experiment_col = "experiment"
        methods_col = "method_codes"
        dec_col = "dir_dec"
        inc_col = "dir_inc"
        moment_col = "magn_moment"
        meas_temp_col = "meas_temp"
        dc_field_col = "treat_dc_field"
        dc_field_phi_col = "treat_dc_field_phi"
        dc_field_theta_col = "treat_dc_field_theta"
        mw_power_col = "treat_mw_power"
        mw_time_col = "treat_mw_time"
        mw_integral_col = "treat_mw_integral"
        meas_descr_col = "description"
        treat_temp_col = "treat_temp"
        ac_field_col = "treat_ac_field"
        spec_type_col = "geologic_types"
        spec_lithology_col = "lithologies"
        spec_class_col = "geologic_classes"
        spec_dip_col = "dip"
        spec_azimuth_col = "azimuth"
        spec_height_col = "height"
        spec_descr_col = "description"
        spec_vol_col = "volume"
        spec_density_col = "density"
        date_col = "timestamp"
        meas_type = "measurements"
        spec_type = "specimens"

    specimen_headers = []
    seqnum = 1
    MagRecs = []
    measurement_headers = []
    ErRecs = []
    unoriented_zero = []
    # specimens given an azimuth and dip from Sample Dec and Sample Dip
    oriented = []
    input_dir_path, output_dir_path = pmag.fix_directories(input_dir_path, output_dir_path)
    if not os.path.isdir(input_dir_path):
        print("-W- No such input directory: {}".format(input_dir_path))
        return False, "No such input directory: {}".format(input_dir_path)

    samp_name_cons = {1: 'sample=specimen', 2: 'no. of terminate characters', 3: 'character delimited'}
    if samp_name_con not in samp_name_cons.values():
        samp_name_con =  samp_name_cons.get(int(samp_name_con), 'sample=specimen')
    if samp_name_con == 'no. of terminate characters' and not samp_num_chars:
        print("-W- You have selected the sample naming convention: 'no. of terminate characters',\n    but have provided the number of characters as 0.\n    Defaulting to use 'sample=specimen' instead.")
        samp_name_con = 'sample=specimen'

    site_name_cons =  {1: 'site=sample', 2: 'no. of terminate characters', 3: 'character delimited'}
    if site_name_con not in site_name_cons.values():
        site_name_con = site_name_cons.get(int(site_name_con), 'site=sample')
    if site_name_con == 'no. of terminate characters' and not site_num_chars:
        print("-W- You have selected the site naming convention: 'no. of terminate characters',\n    but have provided the number of characters as 0.\n    Defaulting to use 'site=sample' instead.")
        site_name_con = 'site=sample'

    # -----------------------------------
    # Read file and sort data by specimen
    # -----------------------------------

    livdb_files = []
    for files in os.listdir(input_dir_path):
        if files.endswith(".livdb") or files.endswith(".livdb.csv") or files.endswith(".csv"):
            livdb_files.append(files)
            fname = os.path.join(input_dir_path, files)
            print("Open file: ", fname)
            fin = open(fname, 'r')
            Data = {}
            header_codes = ['Sample code', 'Sample Dip', 'Sample Dec', 'Height', 'Position', 'Thickness', 'Unit Dip', 'Unit Dip Direction', 'Site Latitude',
                            'Site Longitude', 'Experiment Type', 'Name of measurer', 'Magnetometer name', 'Demagnetiser name', 'Specimen/Experiment Comment',
                            'Database version', 'Conversion Version', 'Sample Volume', 'Sample Density']

            meas_codes = ['Treatment (aka field)', 'Microwave Power', 'Microwave Time', 'moment_X', 'moment_Y', 'moment_Z', 'Mass', 'Applied field Intensity', 'Applied field Dec',
                          'Applied field Inc', 'Measurement Date', 'Measurement Time', 'Measurement Remark', 'Step Number', 'Step Type', 'Tristan Gain', 'Microwave Power Integral',
                          'JR6 Error', 'FiT Smm', 'Utrecht Error', 'AF Demag/Remag Peak Field', 'TH Demag/Remag Peak Temperature']

            line_number = 0
            continue_reading = True
            while continue_reading:
                # first line is the header
                this_specimen = True
                while this_specimen == True:
                    line = fin.readline()
                    line_number += 1
                    if not line:
                        continue_reading = False
                        break

                    # -------------------------------
                    # Read information from Header and body
                    # The data is stored in a dictionary:
                    # Data[specimen][Experiment_Type]['header_data']=tmp_header_data  --> a dictionary with header data
                    # Data[specimen][Experiment_Type]['meas_data']=[dict1, dict2, ...] --> a list of dictionaries with measurement data
                    # -------------------------------

                    header = line.strip('\n').split(",")
                    #header=str(this_line[0]).split()+ this_line[1:-1]

                    # header consists of fields separated by spaces and "|"

            # if len (header) > 15:
            ##                this_line_data[14:]=" ".join(this_line_data[14:])
            # del(this_line_data[15:])

                    # warning if missing info.

                    if len(header) < 19:
                        print("missing data in header.Line %i" %
                              line_number)
                        print(header)
                    # read header and sort in a dictionary
                    tmp_header_data = {}

                    for i in range(len(header_codes)):
                        tmp_header_data[header_codes[i]] = header[i]
                    specimen = tmp_header_data['Sample code']
                    Experiment_Type = tmp_header_data['Experiment Type']

                    if specimen not in list(Data.keys()):
                        Data[specimen] = {}
                    if Experiment_Type in list(Data[specimen].keys()):
                        print(
                            "-E- specimen %s has duplicate Experimental type %s. check it!" % (specimen, Experiment_Type))

                    Data[specimen][Experiment_Type] = {}
                    Data[specimen][Experiment_Type]['header_data'] = tmp_header_data
                    Data[specimen][Experiment_Type]['meas_data'] = []

                    # ---------------------------------------------------
                    # Read information from body and sort in dictonaries
                    # ---------------------------------------------------

                    while this_specimen:
                        line = fin.readline()
                        line_number += 1
                        # each specimen ends with "END" statement
                        if "END" in line:
                            this_specimen = False
                            break
                        # this_line=line.strip('\n').split("|")
                        #this_line_data=str(this_line[0]).split()+ this_line[1:-1]
                        this_line_data = line.strip('\n').split(",")
                        if len(this_line_data) < 22:
                            print("missing data in Line %i" %
                                  line_number)
                            print(this_line_data)
                            all_null = True
                            for i in this_line_data:
                                if i:
                                    all_null = False
                            if all_null:
                                this_specimen = False
                                break

                        tmp_data = {}
                        for i in range(len(this_line_data)):
                            tmp_data[meas_codes[i]] = this_line_data[i]
                        step = re.match(r'"?(\d+)(NRM|[ZIPTO])(: Thellier:|"?$)',
                                        tmp_data.get('Measurement Remark', '').strip())
                        if step and ('Thellier' in step[3] or not tmp_data.get('Step Type', '').strip()):
                            if (tmp_data['Step Type'].strip() and
                                    [tmp_data['Step Number'].strip(), tmp_data['Step Type'].strip()] != [step[1], step[2]]):
                                Data[specimen][Experiment_Type]['misplaced'] = True
                            tmp_data['Step Number'], tmp_data['Step Type'] = step[1], step[2]
                        if not any(float((tmp_data.get(axis) or '').strip() or 0)
                                   for axis in ('moment_X', 'moment_Y', 'moment_Z')):
                            print("-W- specimen {}: line {} has no moment and is left out".format(
                                specimen.strip(), line_number))
                            continue
                        Data[specimen][Experiment_Type]['meas_data'].append(
                            tmp_data)
            fin.close()

            # -----------------------------------
            # Convert to MagIC
            # -----------------------------------

            for specimen in Data:
                for Experiment_Type in list(Data[specimen]):
                    # "MW-IZZI+" and "TH-IZZI+" for "MW-PI-IZZI+" and "TH-PI-IZZI+"
                    full_type = re.sub("^(MW|TH)-(?!PI-|D$)", r"\1-PI-", Experiment_Type)
                    if full_type not in Data[specimen]:
                        Data[specimen][full_type] = Data[specimen].pop(Experiment_Type)
                    # a specimen without measurements is left out
                    if not Data[specimen].get(full_type, {}).get('meas_data'):
                        Data[specimen].pop(full_type, None)
            file_dates = [line['Measurement Date'].strip().strip('"') for experiments in Data.values()
                          for experiment in experiments.values() for line in experiment['meas_data']]
            file_day_first = _livdb_day_first(file_dates)
            unsettled = []

            specimens_list = list(Data.keys())
            specimens_list.sort()
            for specimen in specimens_list:
                Experiment_Types_list = list(Data[specimen].keys())
                Experiment_Types_list.sort()
                for Experiment_Type in Experiment_Types_list:

                    # -----------------------------------
                    # Assuming that the first line is NRM always
                    # MW-PI-OT+:
                    #  Microwave Thellier Thellier protocol
                    # MW-PI-P:
                    #  Perpendicular method
                    #  demagnetizations until overprint is removed
                    #  then remagnetization perpendicular to the remaining NRM direction
                    # -----------------------------------

                    supported_experiments = ['MW-PI-OT+', 'MW-PI-P', 'MW-PI-C', 'MW-PI-C+', 'MW-PI-C++', 'MW-PI-IZZI', 'MW-PI-IZZI+', 'MW-PI-IZZI++', 'MW-PI-A', 'MW-PI-A+',
                                             'TH-PI-C', 'TH-PI-C+', 'TH-PI-C++', 'TH-PI-IZZI', 'TH-PI-IZZI+', 'TH-PI-IZZI++', 'TH-PI-A', 'TH-PI-A+',
                                             'TH-D', 'AF-D']
                    if Experiment_Type in supported_experiments:

                        dates = [line['Measurement Date'].strip().strip('"')
                                 for line in Data[specimen][Experiment_Type]['meas_data']]
                        day_first = _livdb_day_first(dates)
                        if day_first is None:
                            day_first = file_day_first
                            if day_first is None and any(
                                    _livdb_timestamp(date, '0:00') != _livdb_timestamp(date, '0:00', True) for date in dates):
                                unsettled.append(specimen.strip())
                        unread_dates = []
                        if Data[specimen][Experiment_Type].get('misplaced'):
                            print("-W- specimen {}: the step numbers and types contradict the remarks; those of the remarks "
                                  "are used, and the power integrals are left out".format(specimen.strip()))
                        header_line = Data[specimen][Experiment_Type]['header_data']
                        experiment_treatments, lab_treatments = [], []
                        # a modified Shaw experiment: an AF-D experiment whose remarks name its stages (NRM0, ACQ0,
                        # ARM0, TRM1, ARM1, TRM2, ARM2); the TRM, its temperature and field, is given in the comment
                        remarks = [line['Measurement Remark'].strip().strip('"')
                                   for line in Data[specimen][Experiment_Type]['meas_data']]
                        shaw = Experiment_Type == 'AF-D' and any(re.fullmatch('TRM[0-9]', r) for r in remarks) and \
                            all(re.fullmatch('(NRM|ACQ|ARM|TRM)[0-9]', r) for r in remarks)
                        shaw_trm, shaw_bias = None, None
                        if shaw:
                            trm = re.search(r'([0-9.]+)\s*(uT|\u00b5T|microT)\s*at\s*([0-9.]+)\s*C',
                                            header_line['Specimen/Experiment Comment'])
                            if trm:
                                shaw_trm = (float(trm[1]), float(trm[3]))
                            else:
                                print("-W- specimen {}: the field and temperature of the TRM of the Shaw experiment are "
                                      "not in the comment ('{}'), and are left blank".format(
                                          specimen.strip(), header_line['Specimen/Experiment Comment']))
                            acquisition = [line for line in Data[specimen][Experiment_Type]['meas_data']
                                           if line['Measurement Remark'].strip().strip('"')[:3] == 'ACQ' and
                                           float(line['Applied field Intensity'] or 0)]
                            if acquisition:
                                last = acquisition[-1]
                                shaw_bias = (float(last['Applied field Intensity']), last['Applied field Dec'],
                                             last['Applied field Inc'], float(last['AF Demag/Remag Peak Field'] or 0))
                            stages = [r[:3] for k, r in enumerate(remarks) if k == 0 or r != remarks[k - 1]]
                            restarts = [r for k, (r, line) in enumerate(zip(remarks, Data[specimen][Experiment_Type]['meas_data']))
                                        if k and r == remarks[k - 1] and line['Step Type'].strip() == 'NRM']
                            if stages != ['NRM', 'ACQ', 'ARM', 'TRM', 'ARM', 'TRM', 'ARM'] or restarts:
                                print("-W- specimen {}: the stages of the Shaw experiment are not in the usual order "
                                      "(NRM, ACQ, ARM, TRM, ARM, TRM, ARM){}; check the codes of its steps".format(
                                          specimen.strip(), ", and a stage starts again within " + restarts[0]
                                          if restarts else ""))
                        measurement_running_number = 0
                        for i in range(len(Data[specimen][Experiment_Type]['meas_data'])):
                            meas_line = Data[specimen][Experiment_Type]['meas_data'][i]

                            # check if the same treatment appears more than once. If yes, assuming that the measurements is repeated twice,
                            # ignore the first, and take only the second one

                            if i < (len(Data[specimen][Experiment_Type]['meas_data'])-2):
                                Repeating_measurements = True
                                for key in ["Treatment (aka field)", "Microwave Power", "Microwave Time", "AF Demag/Remag Peak Field", "Applied field Intensity",
                                            "Applied field Dec", "Applied field Inc", "Step Type", "TH Demag/Remag Peak Temperature"]:
                                    if Data[specimen][Experiment_Type]['meas_data'][i][key] != Data[specimen][Experiment_Type]['meas_data'][i+1][key]:
                                        Repeating_measurements = False
                                if Repeating_measurements == True:
                                    print("Found a repeating measurement at line %i, sample %s. taking the last one" % (
                                        i, specimen))
                                    continue
                            # ------------------

                            MagRec = {}
                            # make sure ac field is set
                            MagRec[ac_field_col] = ''
                            # add sequence
                            if data_model_num == 3:
                                MagRec['sequence'] = seqnum
                                seqnum += 1
                            # header_data
                            MagRec[citation_col] = "This study"
                            MagRec[spec_col] = header_line['Sample code'].strip()
                            MagRec[samp_col] = get_sample_name(
                                MagRec[spec_col], [samp_name_con, samp_num_chars])
                            #print('mag rec samp col', MagRec[samp_col])
                            MagRec[site_col] = get_site_name(
                                MagRec[samp_col], [site_name_con, site_num_chars])
                            MagRec[loc_col] = location_name
                            MagRec[analyst_col] = header_line['Name of measurer']
                            MagRec[instrument_col] = header_line['Magnetometer name'] + \
                                ":"+header_line['Demagnetiser name']

                            # meas data
                            MagRec[quality_col] = 'g'
                            MagRec[standard_col] = 'u'
                            MagRec[step_col] = "%i" % measurement_running_number
                            CART = np.array([1e-9*float(meas_line['moment_X']), 1e-9*float(
                                meas_line['moment_Y']), 1e-9*float(meas_line['moment_Z'])])  # Am^2
                            DIR = pmag.cart2dir(CART)
                            MagRec[dec_col] = "%.2f" % DIR[0]
                            MagRec[inc_col] = "%.2f" % DIR[1]
                            MagRec[moment_col] = '%10.3e' % (
                                math.sqrt(sum(CART**2)))
                            # room temp in kelvin
                            MagRec[meas_temp_col] = '273.'

                            # Date (MM-DD-YYYY or MM/DD/YYYY) and time, written as ISO 8601
                            # (local time; the files do not give a time zone). LIVDB writes
                            # 99/99/9999 and 99:99 when there is no date: leave it blank
                            date = meas_line['Measurement Date'].strip().strip("\"")
                            hour = meas_line['Measurement Time'].strip().strip("\"")
                            MagRec[date_col] = ""
                            if not date.startswith("99"):
                                stamp = _livdb_timestamp(date, hour, day_first)
                                if stamp is None:
                                    unread_dates.append(date + " " + hour)
                                else:
                                    MagRec[date_col] = stamp

                            # lab field data: distinguish between PI experiments to AF/Thermal
                            if Experiment_Type == "TH-D" or Experiment_Type == "AF-D":
                                MagRec[dc_field_col] = '0'
                                MagRec[dc_field_phi_col] = '0'
                                MagRec[dc_field_theta_col] = '0'
                            else:
                                labfield = float(
                                    meas_line['Applied field Intensity'])*1e-6
                                MagRec[dc_field_col] = '%8.3e' % (
                                    labfield)
                                MagRec[dc_field_phi_col] = meas_line['Applied field Dec']
                                MagRec[dc_field_theta_col] = meas_line['Applied field Inc']

                            # treatment (MW or Thermal)
                            if "MW-" in Experiment_Type:
                                MagRec[mw_power_col] = meas_line['Microwave Power']
                                MagRec[mw_time_col] = meas_line['Microwave Time']
                                MagRec[mw_integral_col] = meas_line['Microwave Power Integral']
                                if Data[specimen][Experiment_Type].get('misplaced'):
                                    MagRec[mw_integral_col] = ""
                                MagRec[meas_descr_col] = "Step Type"+"-" + \
                                    meas_line['Step Type']+":Step Number-" + \
                                    "%i" % int(
                                        meas_line['Step Number'])
                                # Ron CHECK !!
                                treatment = meas_line['Step Number']
                            elif "TH-" in Experiment_Type:
                                MagRec[treat_temp_col] = "%.2f" % (
                                    float(meas_line['TH Demag/Remag Peak Temperature'])+273)
                                treatment = meas_line['TH Demag/Remag Peak Temperature']
                            elif "AF-" in Experiment_Type:
                                MagRec[ac_field_col] = '%8.3e' % (
                                    float(meas_line['AF Demag/Remag Peak Field'])*1e-3)  # peak field in tesla
                                treatment = meas_line['AF Demag/Remag Peak Field']

                            # -----------------------------------
                            # notice future problems with the first line because "NRM" will not be in the Step Type field
                            # -----------------------------------
                            lab_treatment = ""
                            if len(experiment_treatments) == 0:
                                if float(MagRec[dc_field_col]) == 0 and float(MagRec[dc_field_phi_col]) == 0 and MagRec[dc_field_theta_col] == 0:
                                    lab_treatment = "LT-NO"
                                    experiment_treatments.append('0')
                                    IZorZI = ""
                                elif "NRM" in meas_line['Step Type']:
                                    lab_treatment = "LT-NO"
                                    experiment_treatments.append(
                                        MagRec[dc_field_col])
                                    IZorZI = ""

                            # -----------------------------------
                            # Detect AFD in the first lines of Thelier Type experiments
                            # -----------------------------------

                            no_treatments_yet = True
                            for t in experiment_treatments:
                                t = float(t.strip())
                                if t > 50:
                                    no_treatments_yet=False
                            if no_treatments_yet:
                                if meas_line['AF Demag/Remag Peak Field'] != "" and \
                                   float(meas_line['AF Demag/Remag Peak Field']) != 999 and \
                                   float(meas_line['AF Demag/Remag Peak Field']) != -99 and \
                                   float(meas_line['AF Demag/Remag Peak Field']) != 0:
                                    lab_treatment = "LT-AF-Z"
                                    MagRec[ac_field_col] = '%8.3e' % (
                                        float(meas_line['AF Demag/Remag Peak Field'])*1e-3)  # peak field in tesla

                            # -----------------------------------
                            # Thellier-Thellier protocol:
                            # -----------------------------------

                            if Experiment_Type in ['MW-PI-OT', 'MW-PI-OT+', 'TH-PI-OT', 'TH-PI-OT+']:
                                if Experiment_Type == 'MW-PI-OT+':
                                    lab_protocols_string = "LP-PI-M:LP-PI-II:LP-PI-M-II:LP-PI-ALT-PMRM"
                                elif Experiment_Type == 'MW-PI-OT':
                                    lab_protocols_string = "LP-PI-M:LP-PI-II:LP-PI-M-II"
                                # first line
                                if len(experiment_treatments) == 0 and lab_treatment == "":
                                    lab_treatment = "LT-NO"
                                elif lab_treatment == "LT-NO":
                                    pass
                                # PMRM check
                                elif labfield != 0 and float(treatment) < float(experiment_treatments[-1]):
                                    lab_treatment = "LT-PMRM-I"
                                    if Experiment_Type != 'MW-PI-OT+':
                                        print("-W- WARNING sample %s: Check Experiment_Type ! it is %s, but a pTRM check is found."
                                              % (MagRec[spec_col], Experiment_Type))
                                else:
                                    lab_treatment = "LT-M-I"
                                # experiment_treatments.append(treatment)

                            # -----------------------------------
                            # Coe/Aitken/IZZI protocols:
                            # Coe: N/ZI/.../ZPI/.../ZIT/.../ZPIT/
                            # Aitken: N/IZ/.../IZP/.../ITZ/.../ITZP/
                            # IZZI: N/IZ/ZI/../ZPI/...ITZ/.../ZPIT/.../ITZP/...
                            # -----------------------------------

                            if Experiment_Type in ['MW-PI-C', 'MW-PI-C+', 'MW-PI-C++', 'MW-PI-IZZI', 'MW-PI-IZZI+', 'MW-PI-IZZI++', 'MW-PI-A', 'MW-PI-A+',
                                                   'TH-PI-C', 'TH-PI-C+', 'TH-PI-C++', 'TH-PI-IZZI', 'TH-PI-IZZI+', 'TH-PI-IZZI++', 'TH-PI-A', 'TH-PI-A+']:

                                if Experiment_Type == 'MW-PI-C++':
                                    lab_protocols_string = "LP-PI-M:LP-PI-ZI:LP-PI-M-ZI:LP-PI-ALT-PMRM:LP-PI-BT-MD"
                                elif Experiment_Type == 'MW-PI-C+':
                                    lab_protocols_string = "LP-PI-M:LP-PI-ZI:LP-PI-M-ZI:LP-PI-ALT-PMRM"
                                elif Experiment_Type == 'MW-PI-C':
                                    lab_protocols_string = "LP-PI-M:LP-PI-ZI:LP-PI-M-ZI"
                                elif Experiment_Type == 'MW-PI-IZZI++':
                                    lab_protocols_string = "LP-PI-M:LP-PI-BT-IZZI:LP-PI-ALT-PMRM:LP-PI-BT-MD"
                                elif Experiment_Type == 'MW-PI-IZZI+':
                                    lab_protocols_string = "LP-PI-M:LP-PI-BT-IZZI:LP-PI-ALT-PMRM"
                                elif Experiment_Type == 'MW-PI-IZZI':
                                    lab_protocols_string = "LP-PI-M:LP-PI-BT-IZZI"
                                elif Experiment_Type == 'MW-PI-A+':
                                    lab_protocols_string = "LP-PI-M:LP-PI-IZ:LP-PI-M-IZ:LP-PI-ALT-PMRM"
                                elif Experiment_Type == 'MW-PI-A':
                                    lab_protocols_string = "LP-PI-M:LP-PI-IZ:LP-PI-M-IZ"
                                elif Experiment_Type == 'TH-PI-C++':
                                    lab_protocols_string = "LP-PI-TRM:LP-PI-ZI:LP-PI-TRM-ZI:LP-PI-ALT-PTRM:LP-PI-BT-MD"
                                elif Experiment_Type == 'TH-PI-C+':
                                    lab_protocols_string = "LP-PI-TRM:LP-PI-ZI:LP-PI-TRM-ZI:LP-PI-ALT-PTRM"
                                elif Experiment_Type == 'TH-PI-C':
                                    lab_protocols_string = "LP-PI-TRM:LP-PI-ZI:LP-PI-TRM-ZI"
                                elif Experiment_Type == 'TH-PI-IZZI++':
                                    lab_protocols_string = "LP-PI-TRM:LP-PI-BT-IZZI:LP-PI-ALT-PTRM:LP-PI-BT-MD"
                                elif Experiment_Type == 'TH-PI-IZZI+':
                                    lab_protocols_string = "LP-PI-TRM:LP-PI-BT-IZZI:LP-PI-ALT-PTRM"
                                elif Experiment_Type == 'TH-PI-IZZI':
                                    lab_protocols_string = "LP-PI-TRM:LP-PI-BT-IZZI"
                                elif Experiment_Type == 'TH-PI-A+':
                                    lab_protocols_string = "LP-PI-TRM:LP-PI-IZ:LP-PI-TRM-IZ:LP-PI-ALT-PMRM"
                                elif Experiment_Type == 'TH-PI-A':
                                    lab_protocols_string = "LP-PI-TRM:LP-PI-IZ:LP-PI-TRM-IZ"
                                else:
                                    "-E- ERROR: cant understand protocol type"

                                if "TH-PI" in Experiment_Type:
                                    TH = True
                                    MW = False
                                else:
                                    TH = False
                                    MW = True

                                # -------------------------------------
                                # Special treatment for first line
                                # -------------------------------------

                                if len(experiment_treatments) == 0:
                                    if lab_treatment == "":
                                        lab_treatment = "LT-NO"
                                    elif float(lab_treatment) < 50:
                                        lab_treatment = "LT-NO"
                                    else:
                                        pass

                                # -------------------------------------
                                # Assigning Lab Treatment
                                # -------------------------------------

                                    # a flag for the current state (Z,I,ZP,T)
                                    IZorZI = ""
                                    # Coe:
                                else:
                                    if float(treatment) != 0:
                                        if labfield == 0 and treatment not in experiment_treatments:
                                            lab_treatment = "LT-M-Z"*MW + "LT-T-Z"*TH
                                            IZorZI = "Z"

                                        elif labfield == 0 and treatment in experiment_treatments:
                                            if IZorZI == 'I':
                                                lab_treatment = "LT-M-Z"*MW + "LT-T-Z"*TH
                                                IZorZI = ""
                                            else:
                                                lab_treatment = "LT-PMRM-MD"*MW + "LT-PTRM-MD"*TH

                                        elif labfield != 0 and treatment not in experiment_treatments:
                                            lab_treatment = "LT-M-I"*MW + "LT-T-I"*TH
                                            IZorZI = "I"

                                        elif labfield != 0 and treatment in experiment_treatments:
                                            # if IZorZI=='Z' or IZorZI=='':

                                            prev_treatment = treatment
                                            # print lab_treatments,"lab_treatments"
                                            # print experiment_treatments,"experiment_treatments"
                                            if len(experiment_treatments) > 2 and len(lab_treatments) > 2:
                                                for j in range(len(lab_treatments)-1, 0, -1):
                                                    if "LT-PTRM-I" in lab_treatments[j] or "LT-PMRM-I" in lab_treatments[j]:
                                                        continue
                                                    prev_treatment = experiment_treatments[j]
                                                    break
                                            # print "prev_treatment",prev_treatment
                                            # print "treatment",treatment

                                            if float(treatment) < float(prev_treatment):
                                                lab_treatment = "LT-PMRM-I"*MW + "LT-PTRM-I"*TH
                                                IZorZI == ''
                                            else:
                                                lab_treatment = "LT-M-I"*MW + "LT-T-I"*TH
                                                IZorZI = ""

                                        else:
                                            print("-E- ERROR. specimen %s. Cant relate step %s to the protocol" %
                                                  (MagRec[spec_col], treatment))
                                    elif (lab_treatment == "" and labfield == 0 and
                                          (TH or float(meas_line['Microwave Power'] or 0) == 0)):
                                        lab_treatment = "LT-NO"  # measured again without a treatment

                                # check Step Type in the file and the deduced step from the program
                                if ((lab_treatment == "LT-M-I" or lab_treatment == "LT-T-I") and meas_line['Step Type'] != "I") or \
                                   ((lab_treatment == "LT-M-Z" or lab_treatment == "LT-T-Z") and meas_line['Step Type'] != "Z") or \
                                   ((lab_treatment == "LT-PMRM-I" or lab_treatment == "LT-PTRM-I") and meas_line['Step Type'] != "P") or \
                                   ((lab_treatment == "LT-PMRM-MD" or lab_treatment == "LT-PTRM-MD") and meas_line['Step Type'] != "T"):
                                    print("-W- WARNING sample %s treatment=%s. Step Type is %s but the program assumes %s"
                                          % (MagRec[spec_col], treatment, meas_line['Step Type'], lab_treatment))

                                # experiment_treatments.append(treatment)
                                lab_treatments.append(lab_treatment)
                            # -----------------------------------
                            # Perpendicular method: MW-PI-P :
                            # -----------------------------------

                            if Experiment_Type == 'MW-PI-P':
                                lab_protocols_string = "LP-PI-M:LP-PI-M-PERP"
                                if lab_treatment == "LT-NO":
                                    pass
                                elif labfield == 0:
                                    lab_treatment = "LT-M-Z"
                                else:
                                    lab_treatment = "LT-M-I:LT-NRM-PERP"

                                # experiment_treatments.append(treatment)

                            # -----------------------------------
                            # MW demagnetization
                            # -----------------------------------

                            if Experiment_Type in ['MW-D']:
                                # first line
                                if len(experiment_treatments) == 0 and lab_treatment == "":
                                    if float(treatment) == 0:
                                        lab_treatment = "LT-NO"
                                    else:
                                        lab_treatment = "LT-M-Z"
                                else:
                                    lab_protocols_string = "LP-DIR-M"
                                    lab_treatment = "LT-M-Z"

                                # experiment_treatments.append(treatment)

                            # -----------------------------------
                            # Thermal demagnetization
                            # -----------------------------------

                            if Experiment_Type in ['TH-D']:
                                # the NRM step (found above, or a treatment of 0) is LT-NO
                                lab_protocols_string = "LP-DIR-T"
                                # (an AF cleaning step before the heatings stays LT-AF-Z)
                                if lab_treatment == "LT-AF-Z" and float(treatment) == 0:
                                    pass
                                elif lab_treatment == "LT-NO" or float(treatment) == 0:
                                    lab_treatment = "LT-NO"
                                else:
                                    lab_treatment = "LT-T-Z"

                                # experiment_treatments.append(treatment)

                            # -----------------------------------
                            # AF demagnetization
                            # -----------------------------------

                            if Experiment_Type in ['AF-D'] and shaw:
                                # a modified Shaw experiment, in the stages that the remarks name
                                stage = meas_line['Measurement Remark'].strip().strip('"')[:3]
                                first_of_stage = (i == 0 or Data[specimen][Experiment_Type]['meas_data'][i - 1][
                                    'Measurement Remark'].strip().strip('"') != meas_line['Measurement Remark'].strip().strip('"'))
                                lab_protocols_string = _LIVDB_SHAW_PROTOCOLS
                                field = float(meas_line['Applied field Intensity'] or 0)
                                peak = float(meas_line['AF Demag/Remag Peak Field'] or 0)
                                MagRec[treat_temp_col] = '273'
                                if stage == 'NRM':
                                    lab_treatment = "LT-NO:LP-DIR-AF" if first_of_stage or float(treatment) == 0 \
                                        else "LT-AF-Z:LP-DIR-AF"
                                elif stage == 'ACQ' and field:
                                    lab_treatment = "LT-AF-I:LP-ARM"
                                elif stage == 'TRM' and first_of_stage and not field and not peak:
                                    lab_treatment = "LT-T-I:LP-TRM-AFD"
                                    MagRec[ac_field_col] = '0'
                                    if shaw_trm:
                                        MagRec[treat_temp_col] = "%.2f" % (shaw_trm[1] + 273)
                                        MagRec[dc_field_col] = '%8.3e' % (shaw_trm[0] * 1e-6)
                                        MagRec[dc_field_phi_col], MagRec[dc_field_theta_col] = '', ''
                                elif first_of_stage:
                                    # the ARM given before its demagnetization; where this line gives no field,
                                    # in the peak and bias fields of the last ARM acquisition step of the specimen
                                    lab_treatment = "LT-AF-I:LP-ARM-AFD"
                                    if not field and shaw_bias:
                                        MagRec[dc_field_col] = '%8.3e' % (shaw_bias[0] * 1e-6)
                                        MagRec[dc_field_phi_col], MagRec[dc_field_theta_col] = shaw_bias[1:3]
                                        MagRec[ac_field_col] = '%8.3e' % (shaw_bias[3] * 1e-3)
                                        MagRec[meas_descr_col] = "the fields of the last ARM acquisition step"
                                else:
                                    lab_treatment = "LT-AF-Z:" + ("LP-TRM-AFD" if stage == 'TRM' else "LP-ARM-AFD")
                                if field and lab_treatment.startswith('LT-AF-I'):
                                    MagRec[dc_field_col] = '%8.3e' % (field * 1e-6)
                                    MagRec[dc_field_phi_col] = meas_line['Applied field Dec']
                                    MagRec[dc_field_theta_col] = meas_line['Applied field Inc']
                                MagRec[meas_descr_col] = '; '.join(
                                    x for x in ('Shaw stage ' + meas_line['Measurement Remark'].strip().strip('"'),
                                                MagRec.get(meas_descr_col)) if x)
                            elif Experiment_Type in ['AF-D']:
                                # the NRM step (found above, or a peak field of 0) is LT-NO
                                lab_protocols_string = "LP-DIR-AF"
                                if lab_treatment == "LT-NO" or float(treatment) == 0:
                                    lab_treatment = "LT-NO"
                                else:
                                    lab_treatment = "LT-AF-Z"

                            experiment_treatments.append(treatment)

                            # -----------------------------------

                            MagRec[methods_col] = lab_treatment + \
                                ":"+lab_protocols_string
                            MagRec[methods_col] = MagRec[methods_col].strip(':')
                            MagRec[experiment_col] = specimen + \
                                ":"+lab_protocols_string
                            if data_model_num == 3:
                                MagRec['measurement'] = MagRec[experiment_col] + "_" + MagRec[step_col]
                            MagRecs.append(MagRec)
                            measurement_running_number += 1
                            headers = list(MagRec.keys())
                            for key in headers:
                                if key not in measurement_headers:
                                    measurement_headers.append(
                                        key)
                        if unread_dates:
                            print("-W- specimen {}: the date and time of {} measurement(s) could not be read (e.g. '{}') "
                                  "and are left blank".format(specimen.strip(), len(unread_dates), unread_dates[0]))

                    else:
                        print("-W- the {} measurements of specimen {} are left out: experiment type '{}' is not "
                              "supported. Please report it on https://github.com/PmagPy/PmagPy/issues".format(
                                  len(Data[specimen][Experiment_Type]['meas_data']), specimen.strip(), Experiment_Type))

            if unsettled:
                print("-W- {}: the dates of {} specimens ({}) can be read as month/day/year and as day/month/year, and "
                      "are read as month/day/year".format(files, len(unsettled), ', '.join(unsettled[:5]) +
                                                          (', ...' if len(unsettled) > 5 else '')))

            # -----------------------------------
            # Convert Headers data to specimens
            # -----------------------------------

            for specimen in specimens_list:
                #print(specimen)
                Experiment_Types_list = list(Data[specimen].keys())
                Experiment_Types_list.sort()
                for Experiment_Type in Experiment_Types_list:
                    #print(Experiment_Type)
                    if Experiment_Type in supported_experiments:
                        header_line = Data[specimen][Experiment_Type]['header_data']
                        ErRec = {}
                        ErRec[citation_col] = "This study"
                        ErRec[spec_col] = header_line["Sample code"]
                        ErRec[samp_col] = get_sample_name(
                            ErRec[spec_col], [samp_name_con, samp_num_chars])
                        ErRec[site_col] = get_site_name(
                            ErRec[samp_col], [site_name_con, site_num_chars])
                        ErRec[loc_col] = location_name

                        ErRec[spec_type_col] = "Not Specified"
                        ErRec[spec_lithology_col] = "Not Specified"
                        ErRec[spec_class_col] = "Not Specified"

                        # Sample Dec is the azimuth + 90 and Sample Dip the dip of the core
                        # (MagIC dip + 90): an assumption, see the docstring; 99/999, and 0/0,
                        # mean not oriented
                        try:
                            sample_dip = float(header_line['Sample Dip'])
                            sample_dec = float(header_line['Sample Dec'])
                        except ValueError:
                            sample_dip, sample_dec = 99, 999
                        ErRec[spec_dip_col] = ""
                        ErRec[spec_azimuth_col] = ""
                        if sample_dip == 0 and sample_dec == 0:
                            unoriented_zero.append(ErRec[spec_col])
                        elif sample_dip not in (99, -99) and sample_dec not in (999, -99):
                            ErRec[spec_dip_col] = '%g' % (sample_dip - 90)
                            ErRec[spec_azimuth_col] = '%g' % ((sample_dec - 90) % 360)
                            oriented.append(ErRec[spec_col])
                        ErRec[spec_height_col] = header_line['Height']
                        ErRec[spec_descr_col] = header_line['Specimen/Experiment Comment']
                        # Sample Volume is in cc; 0, 999 and -99 mean not given
                        try:
                            sample_volume = float(header_line['Sample Volume'])
                        except ValueError:
                            sample_volume = 0
                        if sample_volume > 0 and sample_volume != 999:
                            ErRec[spec_vol_col] = "%e" % (sample_volume*1e-6)
                        else:
                            ErRec[spec_vol_col] = ""

                        ErRec[spec_density_col] = header_line['Sample Density']

                        ErRecs.append(ErRec)
                        headers = list(ErRec.keys())
                        for key in headers:
                            if key not in specimen_headers:
                                specimen_headers.append(key)


    if unoriented_zero:
        print("-W- {} specimens have Sample Dip and Sample Dec both 0 (e.g. {}), taken as not oriented "
              "(Livdb's code for unknown is 99/999); no azimuth or dip is written for them".format(
                  len(unoriented_zero), ", ".join(unoriented_zero[:3])))
    if oriented:
        print("-W- the azimuth and dip of {} specimen(s) are Sample Dec - 90 and Sample Dip - 90 of the file "
              "headers, the convention of the Liverpool files of Lloyd et al. (2026), which is not documented "
              "for the format: check them against your field records".format(len(oriented)))
    if not MagRecs:
        if livdb_files:
            message = "no measurements of a supported experiment type in {}".format(", ".join(livdb_files))
        else:
            message = "no .livdb, .livdb.csv or .csv files in {}".format(input_dir_path)
        print("-E- " + message)
        return False, message
    # LIVDB writes 999 (phi) and 99 (theta), or -99, where the field direction is not
    # given; MagIC wants a blank, and phi in 0-360
    for rec in MagRecs:
        for col, placeholders in [(dc_field_phi_col, (999, -99)), (dc_field_theta_col, (99, -99))]:
            value = str(rec.get(col, "")).strip()
            try:
                number = float(value)
            except ValueError:  # blank, or not a number: keep as in the file
                continue
            if number in placeholders:
                rec[col] = ""
            elif col == dc_field_phi_col:
                rec[col] = "%g" % (number % 360)
    # -------------------------------------------
    #  measurements.txt
    # -------------------------------------------

    meas_out = pmag.resolve_file_name(meas_out, output_dir_path)
    # every record has every column: magic_write takes the columns of the first
    for rec in MagRecs:
        for key in measurement_headers:
            rec.setdefault(key, '')
    pmag.magic_write(meas_out, MagRecs, meas_type)

    # -------------------------------------------
    #  specimens.txt
    # -------------------------------------------

    spec_out = pmag.resolve_file_name(spec_out, output_dir_path)
    pmag.magic_write(spec_out, ErRecs, spec_type)

    # propagate samples/specimens/sites/locations to their own files
    custom_filenames = {'measurements': meas_out, 'specimens': spec_out,
                        'samples': samp_out, 'sites': site_out,
                        'locations': loc_out}
    con = cb.Contribution(output_dir_path, custom_filenames=custom_filenames)
    con.propagate_measurement_info()
    if data_model_num == 3:
        _fill_required_codes_in_contribution(con)
    # remove invalid columns
    con.remove_non_magic_cols()
    # write all data out to file
    for dtype in con.tables:
        con.write_table_to_file(dtype)

    return True, meas_out

    # -------------------------------------------



### Legacy single-specimen laboratory formats: NGU, East Anglia, Munich

_LEGACY_LAB_UNITS_NOTE = ('the intensity column is read as mA/m (as Paleomagnetism.org reads it); '
                          'the file does not state its unit')


def _legacy_lab_rows(lab_file):
    """The non-blank lines of a legacy laboratory file, split on white space and commas."""
    with open(lab_file, 'r', encoding='latin-1') as f:
        lines = f.read().splitlines()
    return [[p for p in re.split(r'[,\s]+', line.strip()) if p] for line in lines if line.strip()]


def _legacy_lab_number(text, file_name, what):
    try:
        return float(text)
    except ValueError:
        raise ValueError('{}: {} "{}" is not a number'.format(file_name, what, text))


def _legacy_lab_convert(parsed, format_label, dir_path, input_dir_path, meas_file, spec_file, samp_file,
                        site_file, loc_file, specnum, samp_con, location, lat, lon, noave, meth_code,
                        instrument, user, tolerance, demag, volume):
    """
    Write the MagIC tables for specimens read by one of the legacy single-specimen readers.

    Each item of ``parsed`` is a dict with: file (name), specimen, azimuth and dip (MagIC
    convention, of the specimen X axis), bed_dip_direction and bed_dip, volume (cm3, or None),
    header_notes (header fields not converted), steps: dicts with step (the label as a number),
    intensity (mA/m), Dsp, Isp (specimen coordinates), Dge, Ige (geographic, as stored in the
    file) and Dtc, Itc (tilt corrected, or None).
    """
    version_num = pmag.get_version()
    specnum = - int(specnum)
    samp_con = str(samp_con)
    samp_con, Z, message = pmag.parse_samp_con(samp_con)
    if message:
        print(message)
        return False, message
    demag = str(demag).strip().upper()
    if demag not in ('AF', 'T'):
        message = ('{} files do not say how the specimens were demagnetized: give demag="AF" (steps in mT) '
                   'or demag="T" (steps in degrees C)').format(format_label)
        print(message)
        return False, message
    output_dir_path = dir_path
    meas_file = pmag.resolve_file_name(meas_file, output_dir_path)
    spec_file = pmag.resolve_file_name(spec_file, output_dir_path)
    samp_file = pmag.resolve_file_name(samp_file, output_dir_path)
    site_file = pmag.resolve_file_name(site_file, output_dir_path)
    loc_file = pmag.resolve_file_name(loc_file, output_dir_path)
    print('-W- {}: {}'.format(format_label, _LEGACY_LAB_UNITS_NOTE))

    MeasRecs, SpecRecs, SampRecs, SiteRecs = [], [], [], []
    orientations, site_names = {}, []
    for item in parsed:
        file_name, specimen = item['file'], item['specimen']
        if specnum != 0:
            sample = specimen[:specnum]
        else:
            sample = specimen
        site = pmag.parse_site(sample, samp_con, Z)
        if not site:
            message = '{}: no site name from sample {} with naming convention {}'.format(
                file_name, sample, samp_con)
            print(message)
            return False, message
        azimuth, dip = item['azimuth'], item['dip']
        bed_dip_direction, bed_dip = item['bed_dip_direction'], item['bed_dip']
        steps = item['steps']

        # the directions the file stores, calculated again from the orientation and bedding
        calculated = [pmag.dogeo(s['Dsp'], s['Isp'], azimuth, dip) for s in steps]
        misfit = np.max(pmag.angle(np.array(calculated), np.array([[s['Dge'], s['Ige']] for s in steps])))
        if misfit > tolerance:
            message = ('{}: geographic directions calculated from the sample orientation differ from those '
                       'in the file by up to {:.1f} degrees').format(file_name, misfit)
            print(message)
            return False, message
        print('{}: geographic directions reproduced to {:.2f} degrees'.format(file_name, misfit))
        if bed_dip != 0:
            print('-W- {}: the first bedding field is read as the dip direction (as Paleomagnetism.org '
                  'reads it); no file with tilted bedding has been checked'.format(file_name))
        tilted = [s for s in steps if s.get('Dtc') is not None]
        if tilted:
            calculated = [pmag.dotilt(s['Dge'], s['Ige'], bed_dip_direction, bed_dip) for s in tilted]
            misfit = np.max(pmag.angle(np.array(calculated), np.array([[s['Dtc'], s['Itc']] for s in tilted])))
            if misfit > tolerance:
                message = ('{}: tilt-corrected directions calculated from the bedding differ from those in '
                           'the file by up to {:.1f} degrees').format(file_name, misfit)
                print(message)
                return False, message

        # specimen volume: from the file, or the volume argument
        spec_volume = item['volume'] if item['volume'] else (float(volume) if volume else None)

        # measurements
        rows = []
        for k, s in enumerate(steps):
            MeasRec = {'specimen': specimen, 'citations': 'This study', 'software_packages': version_num,
                       'treat_temp': '%8.3e' % (273), 'meas_temp': '%8.3e' % (273), 'treat_ac_field': '0',
                       'quality': 'g', 'standard': 'u'}
            treat = s['step']
            # the first row is the NRM when its step is 0, or room temperature (25 C or less) for a thermal file
            if k == 0 and (treat == 0 or (demag == 'T' and treat <= 25)):
                meas_type = 'LT-NO'
                if treat != 0:
                    MeasRec['description'] = 'step {:g} in the file, taken as the NRM'.format(treat)
            elif demag == 'T':
                meas_type = 'LT-T-Z'
                MeasRec['treat_temp'] = '%8.3e' % (treat + 273.)  # temp in kelvin
            else:
                meas_type = 'LT-AF-Z'
                MeasRec['treat_ac_field'] = '%8.3e' % (treat * 1e-3)  # mT to tesla
            magn_volume = s['intensity'] * 1e-3  # mA/m to A/m
            MeasRec['magn_volume'] = '%10.3e' % magn_volume
            if spec_volume:
                MeasRec['magn_moment'] = '%10.3e' % (magn_volume * spec_volume * 1e-6)  # cm3 to m3
            MeasRec['dir_dec'] = '%7.1f' % (s['Dsp'])
            MeasRec['dir_inc'] = '%7.1f' % (s['Isp'])
            MeasRec['method_codes'] = meas_type
            if instrument:
                MeasRec['instrument_codes'] = instrument
            if user:
                MeasRec['analysts'] = user
            rows.append(MeasRec)
        if not noave:
            rows = _rs3_average_repeats(rows)
            for MeasRec in rows:
                if MeasRec.get('averaged') and spec_volume:
                    # the moment of the mean magnetization, not that of the last repeat
                    MeasRec['magn_moment'] = '%10.3e' % (float(MeasRec['magn_volume']) * spec_volume * 1e-6)
        types = [row['method_codes'] for row in rows]
        protocols = [code for meas_type, code in (('LT-T-Z', 'LP-DIR-T'), ('LT-AF-Z', 'LP-DIR-AF'))
                     if meas_type in types] or ['LP-NO']
        experiment = specimen + '_' + '_'.join(protocols)
        for k, MeasRec in enumerate(rows):
            MeasRec['method_codes'] = ':'.join([MeasRec['method_codes']] + protocols + (
                ['DE-VM'] if MeasRec.pop('averaged', False) else []))
            MeasRec['experiment'] = experiment
            MeasRec['measurement'] = '{}-{}'.format(experiment, k + 1)
            MeasRec['treat_step_num'] = str(k + 1)
            MeasRec['sequence'] = str(len(MeasRecs) + 1)
            MeasRecs.append(MeasRec)

        SpecRec = {'specimen': specimen, 'sample': sample, 'citations': 'This study',
                   'experiments': experiment, 'method_codes': ':'.join(protocols)}
        if spec_volume:
            SpecRec['volume'] = '%10.3e' % (spec_volume * 1e-6)
        notes = ['{} file {}'.format(format_label, file_name)]
        if item['header_notes']:
            notes.append('header fields not converted: ' + ' '.join(item['header_notes']))
        SpecRec['description'] = '; '.join(notes)
        if user:
            SpecRec['analysts'] = user
        SpecRecs.append(SpecRec)

        if sample not in orientations:
            orientations[sample] = (azimuth, dip, bed_dip_direction, bed_dip)
            SampRec = {'sample': sample, 'site': site, 'citations': 'This study',
                       'azimuth': '%7.1f' % (azimuth % 360.), 'dip': '%7.1f' % (dip),
                       'method_codes': meth_code if meth_code else 'SO-NO'}
            if bed_dip != 0:
                SampRec['bed_dip_direction'] = '%7.1f' % (bed_dip_direction % 360.)
                SampRec['bed_dip'] = '%7.1f' % (bed_dip)
            if user:
                SampRec['analysts'] = user
            SampRecs.append(SampRec)
        elif orientations[sample] != (azimuth, dip, bed_dip_direction, bed_dip):
            print('-W- specimen {} has a different orientation or bedding from an earlier specimen of '
                  'sample {}; the sample keeps the first'.format(specimen, sample))
        if site not in site_names:
            site_names.append(site)
            SiteRecs.append({'site': site, 'location': location, 'citations': 'This study',
                             'lat': lat, 'lon': lon})

    if not MeasRecs:
        print('no measurements found in the {} files'.format(format_label))
        return False, 'no measurements found in the {} files'.format(format_label)

    LocRec = {'location': location, 'citations': 'This study'}
    if str(lat).strip() != "" and str(lon).strip() != "":
        LocRec['lat_n'] = LocRec['lat_s'] = lat
        LocRec['lon_e'] = LocRec['lon_w'] = lon

    con = cb.Contribution(output_dir_path, read_tables=[])
    _fill_required_codes(SpecRecs, SampRecs, MeasRecs)
    con.add_magic_table_from_data(dtype='specimens', data=SpecRecs)
    con.add_magic_table_from_data(dtype='samples', data=SampRecs)
    con.add_magic_table_from_data(dtype='sites', data=SiteRecs)
    con.add_magic_table_from_data(dtype='locations', data=[LocRec])
    con.add_magic_table_from_data(dtype='measurements', data=MeasRecs)
    con.tables['specimens'].write_magic_file(custom_name=spec_file, dir_path=dir_path)
    con.tables['samples'].write_magic_file(custom_name=samp_file, dir_path=dir_path)
    con.tables['sites'].write_magic_file(custom_name=site_file, dir_path=dir_path)
    con.tables['locations'].write_magic_file(custom_name=loc_file, dir_path=dir_path)
    con.tables['measurements'].write_magic_file(custom_name=meas_file, dir_path=dir_path)
    return True, meas_file


def _legacy_lab_files(mag_file, input_dir_path):
    if isinstance(mag_file, (list, tuple)):
        return [pmag.resolve_file_name(f, input_dir_path) for f in mag_file]
    return [pmag.resolve_file_name(mag_file, input_dir_path)] if mag_file else []


def _legacy_lab_read(mag_file, input_dir_path, read_one, format_label):
    """Read every file with ``read_one``; returns (parsed list, '') or (None, message)."""
    files = _legacy_lab_files(mag_file, input_dir_path)
    if not files:
        return None, 'no {} file given'.format(format_label)
    parsed = []
    for lab_file in files:
        try:
            parsed.append(read_one(lab_file))
        except (IOError, ValueError, IndexError) as ex:
            message = str(ex) if not isinstance(ex, IndexError) else '{}: a line has too few fields'.format(
                os.path.split(lab_file)[1])
            return None, message
    return parsed, ''


def _ngu_read_file(ngu_file, rows=None):
    file_name = os.path.split(ngu_file)[1]
    rows = _legacy_lab_rows(ngu_file) if rows is None else rows
    head = rows[0]
    num = lambda text, what: _legacy_lab_number(text, file_name, what)
    item = {'file': file_name, 'specimen': head[0],
            'azimuth': num(head[1], 'azimuth'), 'dip': -num(head[2], 'hade'),
            'bed_dip_direction': num(head[3], 'bedding'), 'bed_dip': num(head[4], 'bedding dip'),
            'volume': num(head[5], 'volume'), 'header_notes': head[6:], 'steps': []}
    for row in rows[1:]:
        item['steps'].append({'step': num(row[0], 'step'), 'intensity': num(row[1], 'intensity'),
                              'Dge': num(row[2], 'declination'), 'Ige': num(row[3], 'inclination'),
                              'Dsp': num(row[5], 'declination'), 'Isp': num(row[6], 'inclination')})
    return item


def _anglia_read_file(anglia_file, rows=None):
    file_name = os.path.split(anglia_file)[1]
    rows = _legacy_lab_rows(anglia_file) if rows is None else rows
    head = rows[0]
    num = lambda text, what: _legacy_lab_number(text, file_name, what)
    item = {'file': file_name, 'specimen': head[0],
            'azimuth': num(head[1], 'azimuth'), 'dip': num(head[2], 'core dip') - 90.,
            'bed_dip_direction': num(head[3], 'bedding'), 'bed_dip': num(head[4], 'bedding dip'),
            'volume': num(head[5], 'volume'), 'header_notes': head[6:], 'steps': []}
    for row in rows[1:]:
        # the specimen x axis points the other way: D in the file is 180 - D in MagIC's convention
        item['steps'].append({'step': num(row[0], 'step'), 'intensity': num(row[1], 'intensity'),
                              'Dge': num(row[2], 'declination'), 'Ige': num(row[3], 'inclination'),
                              'Dsp': (180. - num(row[5], 'declination')) % 360.,
                              'Isp': num(row[6], 'inclination')})
    return item


def _munich_read_file(munich_file, rows=None):
    file_name = os.path.split(munich_file)[1]
    rows = _legacy_lab_rows(munich_file) if rows is None else rows
    head = rows[0]
    num = lambda text, what: _legacy_lab_number(text, file_name, what)
    item = {'file': file_name, 'specimen': head[0],
            'azimuth': num(head[1], 'azimuth'), 'dip': -num(head[2], 'hade'),
            'bed_dip_direction': num(head[3], 'bedding'), 'bed_dip': num(head[4], 'bedding dip'),
            'volume': None, 'header_notes': head[5:], 'steps': []}
    for row in rows[1:]:
        item['steps'].append({'step': num(row[0], 'step'), 'intensity': num(row[1], 'intensity'),
                              'Dsp': num(row[3], 'declination'), 'Isp': num(row[4], 'inclination'),
                              'Dge': num(row[5], 'declination'), 'Ige': num(row[6], 'inclination'),
                              'Dtc': num(row[7], 'declination'), 'Itc': num(row[8], 'inclination')})
    return item


def legacy_lab_format(text, file_name=''):
    """
    Which of the legacy single-specimen formats (NGU, East Anglia, Munich) a
    file is in, from its text.

    The three layouts are told apart by their stored geographic directions:
    the file is read with each format's reader, and a format is recognised
    when the orientation it reads reproduces the stored geographic directions
    of every step to within 1 degree (NGU and East Anglia files have the same
    layout but different orientation conventions).

    Parameters
    ----------
    text : str
        the text of the file, or its beginning (a last line cut short is
        left out)
    file_name : str
        for messages only

    Returns
    ---------
    str : 'ngu', 'anglia' or 'munich', or '' when none or more than one
        format reproduces the stored directions
    """
    lines = text.splitlines()
    rows = [[p for p in re.split(r'[,\s]+', line.strip()) if p] for line in lines if line.strip()]
    if len(rows) < 2:
        return ''
    found = []
    for key, read_one in (('ngu', _ngu_read_file), ('anglia', _anglia_read_file), ('munich', _munich_read_file)):
        try:
            item = read_one(file_name, rows=rows)
            calculated = [pmag.dogeo(s['Dsp'], s['Isp'], item['azimuth'], item['dip']) for s in item['steps']]
            stored = [[s['Dge'], s['Ige']] for s in item['steps']]
            misfit = np.max(pmag.angle(np.array(calculated), np.array(stored)))
        except (ValueError, IndexError):
            continue
        if misfit < 1.:
            found.append(key)
    return found[0] if len(found) == 1 else ''


def ngu(mag_file, dir_path=".", input_dir_path="",
        meas_file="measurements.txt", spec_file="specimens.txt",
        samp_file="samples.txt", site_file="sites.txt", loc_file="locations.txt",
        specnum=0, samp_con='1', location="unknown", lat="", lon="",
        noave=True, meth_code="", instrument="", user="", tolerance=0.5, demag="", volume=""):
    """
    Convert files in the format of the Geological Survey of Norway (NGU) to MagIC format files.

    The format is read as Paleomagnetism.org reads it (importNGU), with one
    correction: of the two directions on each line, the first is geographic and
    the second is in specimen coordinates (the specimen direction rotated with the
    header's orientation reproduces the first to 0.1 degrees in the example file).

    Parameters
    ----------
    mag_file : str or list of str
        input file name(s), one specimen per file
    dir_path : str
        output directory, default "."
    input_dir_path : str
        input file directory IF different from dir_path, default ""
    meas_file, spec_file, samp_file, site_file, loc_file : str
        output file names, default measurements.txt, specimens.txt, samples.txt,
        sites.txt, locations.txt
    specnum : int
        number of characters at the end of the specimen name that designate the
        specimen, default 0
    samp_con : str
        sample/site naming convention, default '1', see info below
    location : str
        location name, default "unknown"
    lat, lon : float or str
        latitude and longitude of the sites, default ""
    noave : bool
        do not average repeated steps, default True
    meth_code : str
        colon-delimited sample orientation method codes, default "" (written as SO-NO)
    instrument : str
        instrument code for the measurements, default ""
    user : str
        analyst, default ""
    tolerance : float
        largest angle in degrees allowed between the geographic directions stored in
        the file and those calculated from the converted orientation, default 0.5
    demag : str
        'AF' (steps in mT) or 'T' (steps in degrees C); required, since the file
        does not say
    volume : float
        specimen volume in cm3, used only when the header gives none, default ""

    Returns
    ---------
    Tuple : (True or False indicating if conversion was successful, file name written)

    Info
    --------
    Layout:
        header: specimen, core azimuth, hade, bedding dip direction, bedding dip,
        volume (cm3), then two fields that are not documented (kept in the specimen
        description). Each further line: step, intensity, geographic declination and
        inclination, an error estimate (not converted), declination and inclination
        in specimen coordinates, and the text NOT MS.

    Orientation:
        MagIC azimuth = core azimuth and dip = -hade, which reproduce the stored
        geographic directions; the file is not converted when they differ by more
        than tolerance. The first bedding field is read as the dip direction (as
        Paleomagnetism.org reads it); no file with tilted bedding has been checked.

    Units:
        The intensity is read as mA/m (as Paleomagnetism.org reads it) and written
        as magn_volume in A/m; with a volume, magn_moment is written too. The unit
        is not stated in the file. A first step of 25 or less in a thermal file is
        taken as the NRM at room temperature.

    Sample naming convention:
        [1] XXXXY: where XXXX is an arbitrary length site designation and Y
            is the single character sample designation.  e.g., TG001a is the
            first sample from site TG001.    [default]
        [2] XXXX-YY: YY sample from site XXXX (XXX, YY of arbitrary length)
        [3] XXXX.YY: YY sample from site XXXX (XXX, YY of arbitrary length)
        [4-Z] XXXX[YYY]:  YYY is sample designation with Z characters from site XXX
        [5] site name same as sample
        [7-Z] [XXXX]YYY:  XXXX is site designation with Z characters with sample name XXXXYYYY
    """
    input_dir_path, output_dir_path = pmag.fix_directories(input_dir_path, dir_path)
    parsed, message = _legacy_lab_read(mag_file, input_dir_path, _ngu_read_file, 'NGU')
    if parsed is None:
        print(message)
        return False, message
    return _legacy_lab_convert(parsed, 'NGU', output_dir_path, input_dir_path, meas_file, spec_file,
                               samp_file, site_file, loc_file, specnum, samp_con, location, lat, lon,
                               noave, meth_code, instrument, user, tolerance, demag, volume)


def anglia(mag_file, dir_path=".", input_dir_path="",
           meas_file="measurements.txt", spec_file="specimens.txt",
           samp_file="samples.txt", site_file="sites.txt", loc_file="locations.txt",
           specnum=0, samp_con='1', location="unknown", lat="", lon="",
           noave=True, meth_code="", instrument="", user="", tolerance=0.5, demag="", volume=""):
    """
    Convert files in the format of the University of East Anglia to MagIC format files.

    The format is read as Paleomagnetism.org reads it (importAnglia).

    Parameters
    ----------
    mag_file : str or list of str
        input file name(s), one specimen per file
    dir_path : str
        output directory, default "."
    input_dir_path : str
        input file directory IF different from dir_path, default ""
    meas_file, spec_file, samp_file, site_file, loc_file : str
        output file names, default measurements.txt, specimens.txt, samples.txt,
        sites.txt, locations.txt
    specnum : int
        number of characters at the end of the specimen name that designate the
        specimen, default 0
    samp_con : str
        sample/site naming convention, default '1' (see ngu)
    location : str
        location name, default "unknown"
    lat, lon : float or str
        latitude and longitude of the sites, default ""
    noave : bool
        do not average repeated steps, default True
    meth_code : str
        colon-delimited sample orientation method codes, default "" (written as SO-NO)
    instrument : str
        instrument code for the measurements, default ""
    user : str
        analyst, default ""
    tolerance : float
        largest angle in degrees allowed between the geographic directions stored in
        the file and those calculated from the converted orientation, default 0.5
    demag : str
        'AF' (steps in mT) or 'T' (steps in degrees C); required, since the file
        does not say
    volume : float
        specimen volume in cm3, used only when the header gives none, default ""

    Returns
    ---------
    Tuple : (True or False indicating if conversion was successful, file name written)

    Info
    --------
    Layout:
        header: specimen, core azimuth, core dip, bedding dip direction, bedding
        dip, volume (cm3), then two fields that are not documented (100 10 in the
        example; kept in the specimen description). Each further line: step,
        intensity, geographic declination and inclination, an error estimate (not
        converted), declination and inclination in specimen coordinates, and a
        code (CCL in the example; not converted).

    Orientation:
        MagIC azimuth = core azimuth and dip = core dip - 90. The specimen x axis
        of the file points the other way from MagIC's: the specimen declination is
        180 - D. These reproduce the stored geographic directions (0.09 degrees in
        the example); the file is not converted when they differ by more than
        tolerance. The first bedding field is read as the dip direction (as
        Paleomagnetism.org reads it); no file with tilted bedding has been checked.

    Units:
        The intensity is read as mA/m (as Paleomagnetism.org reads it) and written
        as magn_volume in A/m; with a volume, magn_moment is written too. The unit
        is not stated in the file. A first step of 25 or less in a thermal file is
        taken as the NRM at room temperature.
    """
    input_dir_path, output_dir_path = pmag.fix_directories(input_dir_path, dir_path)
    parsed, message = _legacy_lab_read(mag_file, input_dir_path, _anglia_read_file, 'East Anglia')
    if parsed is None:
        print(message)
        return False, message
    return _legacy_lab_convert(parsed, 'East Anglia', output_dir_path, input_dir_path, meas_file, spec_file,
                               samp_file, site_file, loc_file, specnum, samp_con, location, lat, lon,
                               noave, meth_code, instrument, user, tolerance, demag, volume)


def munich(mag_file, dir_path=".", input_dir_path="",
           meas_file="measurements.txt", spec_file="specimens.txt",
           samp_file="samples.txt", site_file="sites.txt", loc_file="locations.txt",
           specnum=0, samp_con='1', location="unknown", lat="", lon="",
           noave=True, meth_code="", instrument="", user="", tolerance=0.5, demag="", volume=""):
    """
    Convert files in the older Munich (LMU) format to MagIC format files.

    The format is read as Paleomagnetism.org reads it (importMunich). LMU now
    writes PaleoMac .pmd files (see pmd).

    Parameters
    ----------
    mag_file : str or list of str
        input file name(s), one specimen per file
    dir_path : str
        output directory, default "."
    input_dir_path : str
        input file directory IF different from dir_path, default ""
    meas_file, spec_file, samp_file, site_file, loc_file : str
        output file names, default measurements.txt, specimens.txt, samples.txt,
        sites.txt, locations.txt
    specnum : int
        number of characters at the end of the specimen name that designate the
        specimen, default 0
    samp_con : str
        sample/site naming convention, default '1' (see ngu)
    location : str
        location name, default "unknown"
    lat, lon : float or str
        latitude and longitude of the sites, default ""
    noave : bool
        do not average repeated steps, default True
    meth_code : str
        colon-delimited sample orientation method codes, default "" (written as SO-NO)
    instrument : str
        instrument code for the measurements, default ""
    user : str
        analyst, default ""
    tolerance : float
        largest angle in degrees allowed between the geographic and tilt-corrected
        directions stored in the file and those calculated from the converted
        orientation and bedding, default 0.5
    demag : str
        'AF' (steps in mT) or 'T' (steps in degrees C); required, since the file
        does not say (Paleomagnetism.org guesses from the last step)
    volume : float
        specimen volume in cm3, the file gives none; with it, magn_moment is
        written as well as magn_volume, default ""

    Returns
    ---------
    Tuple : (True or False indicating if conversion was successful, file name written)

    Info
    --------
    Layout:
        header: specimen, core azimuth, hade, bedding dip direction, bedding dip and
        a label (NRM in the example; kept in the specimen description). Each further
        line: step, intensity, an error estimate (not converted), declination and
        inclination in specimen, geographic and tilt-corrected coordinates.

    Orientation:
        MagIC azimuth = core azimuth and dip = -hade, which reproduce the stored
        geographic directions (0.07 degrees in the example); the bedding, read as
        dip direction and dip, must reproduce the stored tilt-corrected directions.
        The file is not converted when either differs by more than tolerance. No
        file with tilted bedding has been checked.

    Units:
        The intensity is read as mA/m (as Paleomagnetism.org reads it) and written
        as magn_volume in A/m. The unit is not stated in the file. A first step of
        25 or less in a thermal file is taken as the NRM at room temperature.
    """
    input_dir_path, output_dir_path = pmag.fix_directories(input_dir_path, dir_path)
    parsed, message = _legacy_lab_read(mag_file, input_dir_path, _munich_read_file, 'Munich')
    if parsed is None:
        print(message)
        return False, message
    return _legacy_lab_convert(parsed, 'Munich', output_dir_path, input_dir_path, meas_file, spec_file,
                               samp_file, site_file, loc_file, specnum, samp_con, location, lat, lon,
                               noave, meth_code, instrument, user, tolerance, demag, volume)


# MINI_magic conversion

def mini(magfile, dir_path='.', meas_file='measurements.txt',
         data_model_num=3, volume=12, noave=0,
         inst="", user="", methcode="LP-NO", input_dir_path=""):
    """
    Convert the Yale minispin format to MagIC format files

    Parameters
    ----------
    magfile : str
        input file name, required
    dir_path : str
        working directory, default "."
    meas_file : str
        output measurement file name, default "measurements.txt"
    data_model_num : int
        MagIC data model 2 or 3, default 3
    volume : float
        volume in ccs, default 12.
    noave : bool
       do not average duplicate measurements, default False (so by default, DO average)
    inst : str
        instrument, default ""
    user : str
        user name, default ""
    methcode : str
        colon-delimited protocols, include all that apply
        default "LP-NO"
        options include "AF" for demag and "T" for thermal
    input_dir_path : str,
        input file directory IF different from dir_path, default ""

    Returns
    ---------
    Tuple : (True or False indicating if conversion was successful, meas_file name written)

    """

    codes = methcode.split(':')
    demag = "N"
    if "AF" in codes:
        demag = 'AF'
        methcode = "LT-AF-Z"
    if "T" in codes:
        demag = "T"
        methcode = "LP-TRM-TD"

    # initialize
    citation = 'This study'
    MagRecs = []
    version_num = pmag.get_version()
    input_dir_path, dir_path = pmag.fix_directories(input_dir_path, dir_path)
    magfile = pmag.resolve_file_name(magfile, input_dir_path)
    meas_file = pmag.resolve_file_name(meas_file, dir_path)
    input_dir_path = os.path.split(magfile)[0]
    try:
        with open(magfile, 'r') as finput:
            lines = finput.readlines()
    except OSError:
        print("bad mag file name")
        return False, "bad mag file name"
    # convert volume
    volume = 1e-6 * float(volume)
    # set col names based on MagIC 2 or 3
    if data_model_num == 2:
        spec_col = "er_specimen_name"
        loc_col = "er_location_name"
        site_col = "er_site_col"
        samp_col = "er_sample_name"
        software_col = "magic_software_packages"
        treat_temp_col = "treatment_temp"
        meas_temp_col = "measurement_temp"
        treat_ac_col = "treatment_ac_field"
        treat_dc_col = "treatment_dc_field"
        treat_dc_phi_col = "treatment_dc_field_phi"
        treat_dc_theta_col = "treatment_dc_field_theta"
        moment_col = "measurement_magn_moment"
        dec_col = "measurement_dec"
        inc_col = "measurement_inc"
        instrument_col = "magic_instrument_codes"
        analyst_col = "er_analyst_mail_names"
        citations_col = "er_citation_names"
        methods_col = "magic_method_codes"
        quality_col = "measurement_flag"
        meas_standard_col = "measurement_standard"
        meas_name_col = "measurement_number"
    else:
        spec_col = "specimen"
        loc_col = "location"
        site_col = "site"
        samp_col = "sample"
        software_col = "software_packages"
        treat_temp_col = "treat_temp"
        meas_temp_col = "meas_temp"
        treat_ac_col = "treat_ac_field"
        treat_dc_col = "treat_dc_field"
        treat_dc_phi_col = "treat_dc_field_phi"
        treat_dc_theta_col = "treat_dc_field_theta"
        moment_col = "magn_moment"
        dec_col = "dir_dec"
        inc_col = "dir_inc"
        instrument_col = "instrument_codes"
        analyst_col = "analysts"
        citations_col = "citations"
        methods_col = "method_codes"
        quality_col = "quality"
        meas_standard_col = "standard"
        meas_name_col = "experiment"
        meas_seq_col = "sequence"

    # go through the measurements
    seq=1
    for line in lines:
        rec = line.split(',')
        if len(rec) > 1:
            MagRec = {}
            # location-site-specimen_dmagstep; the step is after the last '_',
            # and a '_' in the specimen name (J-99-1_2) separates names like a '-'
            IDs = rec[0].rsplit('_', 1)
            treat = IDs[1]
            MagRec[spec_col] = IDs[0]
            # print(MagRec[spec_col])
            sids = IDs[0].replace('_', '-').split('-')
            MagRec[loc_col] = sids[0]
            MagRec[site_col] = sids[0]+'-'+sids[1]
            if len(sids) == 2:
                MagRec[samp_col] = IDs[0]
            else:
                MagRec[samp_col] = sids[0]+'-'+sids[1]+'-'+sids[2]
            # print(MagRec)
            MagRec[software_col] = version_num
            MagRec[treat_temp_col] = '%8.3e' % (273)  # room temp in kelvin
            MagRec[meas_temp_col] = '%8.3e' % (273)  # room temp in kelvin
            MagRec[treat_ac_col] = '0'
            MagRec[treat_dc_col] = '0'
            MagRec[treat_dc_phi_col] = '0'
            MagRec[treat_dc_theta_col] = '0'
            meas_type = "LT-NO"
            if demag == "AF":
                MagRec[treat_ac_col] = '%8.3e' % (
                    float(treat)*1e-3)  # peak field in tesla
            if demag == "T":
                meas_type = "LT-T-Z"
                MagRec[treat_dc_col] = '%8.3e' % (0)
                MagRec[treat_ac_col] = '0'
                MagRec[treat_temp_col] = '%8.3e' % (
                    float(treat)+273.)  # temp in kelvin
            if demag == "N":
                meas_type = "LT-NO"
                MagRec[treat_ac_col] = '0'
                MagRec[treat_dc_col] = '0'
            MagRec[moment_col] = '%10.3e' % (
                volume*float(rec[3])*1e-3)  # moment in Am2 (from mA/m)
            MagRec[dec_col] = rec[1]
            MagRec[inc_col] = rec[2]
            MagRec[instrument_col] = inst
            MagRec[analyst_col] = user
            MagRec[citations_col] = citation
            MagRec[methods_col] = methcode.strip(':')
            MagRec[quality_col] = 'g'
            MagRec[meas_standard_col] = 'u'
            MagRec[meas_name_col] = '1'
            MagRecs.append(MagRec)

    if data_model_num == 2:
        MagOuts = pmag.measurements_methods(MagRecs, noave)
        pmag.magic_write(meas_file, MagOuts, 'magic_measurements')
    else:
        MagOuts = pmag.measurements_methods3(MagRecs, noave)
        pmag.magic_write(meas_file, MagOuts, 'measurements')
        # nicely parse all the specimen/sample/site/location data
        # and write it to file as well
        dir_path = os.path.split(meas_file)[0]
        con = cb.Contribution(dir_path, read_tables=['measurements'],
                              custom_filenames={'measurements': meas_file})
        con.propagate_measurement_info()
        _fill_required_codes_in_contribution(con)
        for table in con.tables:
            con.write_table_to_file(table)
    print("results put in ", meas_file)
    return True, meas_file

### MsT_magic conversion

def mst(infile, spec_name='unknown', dir_path=".", input_dir_path="",
        meas_file="measurements.txt", samp_infile="samples.txt",
        user="", specnum=0, samp_con="1", labfield=0.5,
        location='unknown', syn=False, data_model_num=3):
    """
    Convert MsT data (T,M) to MagIC measurements format files

    Parameters
    ----------
    infile : str
        input file name
    specimen : str
        specimen name, default "unknown"
    dir_path : str
        working directory, default "."
    input_dir_path : str
        input file directory IF different from dir_path, default ""
    meas_file : str
        output measurement file name, default "measurements.txt"
    samp_infile : str
        existing sample infile (not required), default "samples.txt"
    user : str
        user name, default ""
    specnum : int
        number of characters to designate a specimen, default 0
    samp_con : str
        sample/site naming convention, default '1', see info below
    labfield : float
        field applied during the measurement in tesla, written to
        meas_field_dc, default : .5
    location : str
        location name, default "unknown"
    syn : bool
       synthetic, default False
    data_model_num : int
        MagIC data model 2 or 3, default 3

    Returns
    --------
    type - Tuple : (True or False indicating if conversion was successful, file name written)


    Info
    --------
    Sample naming convention:
        [1] XXXXY: where XXXX is an arbitrary length site designation and Y
            is the single character sample designation.  e.g., TG001a is the
            first sample from site TG001.    [default]
        [2] XXXX-YY: YY sample from site XXXX (XXX, YY of arbitrary length)
        [3] XXXX.YY: YY sample from site XXXX (XXX, YY of arbitrary length)
        [4-Z] XXXX[YYY]:  YYY is sample designation with Z characters from site XXX
        [5] site name = sample name
        [6] site name entered in site_name column in the orient.txt format input file  -- NOT CURRENTLY SUPPORTED
        [7-Z] [XXX]YYY:  XXX is site designation with Z characters from samples  XXXYYY

    """

    # deal with input files
    input_dir_path, dir_path = pmag.fix_directories(input_dir_path, dir_path)
    try:
        infile = pmag.resolve_file_name(infile, input_dir_path)
        with open(infile, 'r') as finput:
            data = finput.readlines()
    except (IOError, FileNotFoundError) as ex:
        print(ex)
        print("bad mag file name")
        return False, "bad mag file name"

    samp_file = pmag.resolve_file_name(samp_infile, input_dir_path)
    if os.path.exists(samp_file):
        Samps, file_type = pmag.magic_read(samp_file)
    else:
        Samps = []

    # parse out samp_con
    samp_con, Z, message = pmag.parse_samp_con(samp_con)
    if message:
        print(message)
        return False, message

    # initialize some stuff
    specnum = - int(specnum)
    citation = 'This study'
    measnum = 1
    MagRecs, specs = [], []
    version_num = pmag.get_version()

    if data_model_num == 2:
        loc_col = "er_location_name"
        software_col = "magic_software_packages"
        field_dc_col = "treatment_dc_field"
        meas_temp_col = "measurement_temp"
        meth_codes_col = "magic_method_codes"
        meas_magnitude_col = "measurement_magnitude"
        spec_col = "er_specimen_name"
        samp_col = "er_sample_name"
        site_col = "er_site_name"
        synthetic_name_col = "er_synthetic_name"
        inst_col = "magic_instrument_codes"
        analyst_col = "er_analyst_mail_names"
        citation_col = "er_citation_names"
        quality_col = "measurement_flag"
        meas_name_col = "measurement_number"
        experiment_col = "magic_experiment_name"
        meas_file_type = "magic_measurements"
        if meas_file == "measurements.txt":
            meas_file = "magic_measurements.txt"
    else:
        loc_col = "location"
        software_col = "software_packages"
        field_dc_col = "meas_field_dc"  # the field applied during the measurement
        meas_temp_col = "meas_temp"
        meth_codes_col = "method_codes"
        meas_magnitude_col = "magn_uncal"
        spec_col = "specimen"
        samp_col = "sample"
        site_col = "site"
        synthetic_name_col = "specimen"
        inst_col = "instrument_codes"
        analyst_col = "analysts"
        citation_col = "citations"
        quality_col = "quality"
        meas_name_col = "measurement"
        experiment_col = "experiment"
        meas_file_type = "measurements"

    meas_file = pmag.resolve_file_name(meas_file, dir_path)
    dir_path = os.path.split(meas_file)[0]

    T0 = float(data[0].split()[0])
    for line in data:
        instcode = ""
        if len(line) > 1:
            MagRec = {}
            if syn == 0:
                MagRec[loc_col] = location
            MagRec[software_col] = version_num
            MagRec[field_dc_col] = labfield
            rec = line.split()
            T = float(rec[0])
            MagRec[meas_temp_col] = '%8.3e' % (
                float(rec[0])+273.)  # temp in kelvin
            if T > T0:
                MagRec[meth_codes_col] = 'LP-MW-I'
            elif T < T0:
                MagRec[meth_codes_col] = 'LP-MC-I'
                T0 = T
            elif data.index(line) == 0: # NRM step
                MagRec[meth_codes_col] = "LP-NO"
            else:
                print('skipping repeated temperature step')
                MagRec[meth_codes_col] = ''
            T0 = T
            MagRec[meas_magnitude_col] = '%10.3e' % (
                float(rec[1]))  # uncalibrated magnitude
            if syn == 0:
                MagRec[spec_col] = spec_name
                MagRec[site_col] = ""
                if specnum != 0:
                    MagRec[samp_col] = spec_name[:specnum]
                else:
                    MagRec[samp_col] = spec_name
                if Samps:
                    for samp in Samps:
                        if samp[samp_col] == MagRec[samp_col]:
                            MagRec[loc_col] = samp.get(loc_col, location)
                            MagRec[site_col] = samp[site_col]
                            break
                elif int(samp_con) != 6:
                    site = pmag.parse_site(
                        MagRec[samp_col], samp_con, Z)
                    MagRec[site_col] = site
                if MagRec[site_col] == "":
                    print('No site name found for: ',
                          MagRec[spec_col], MagRec[samp_col])
                if not MagRec[loc_col]:
                    print('no location name for: ', MagRec[spec_col])
            else: # synthetic
                MagRec[loc_col] = ""
                MagRec[samp_col] = ""
                MagRec[site_col] = ""
                MagRec[spec_col] = ""
                MagRec[synthetic_name_col] = spec_name

            MagRec[inst_col] = instcode
            MagRec[analyst_col] = user
            MagRec[citation_col] = citation
            MagRec[quality_col] = 'g'
            MagRec[meas_name_col] = str(measnum)
            if data_model_num == 3:
                MagRec['sequence'] = measnum
            MagRecs.append(MagRec)
            measnum += 1
    new_MagRecs = []
    for rec in MagRecs:  # sort out the measurements by experiment type
        rec[experiment_col] = spec_name
        if rec[meth_codes_col] == 'LP-MW-I':
            rec[experiment_col] = spec_name + ':LP-MW-I:Curie'
        elif rec[meth_codes_col] == 'LP-MC-I':
            rec[experiment_col] = spec_name +':LP-MC-I'
        elif rec[meth_codes_col] == "LP-NO":
            rec[experiment_col] = spec_name + ":LP-NO"
        if data_model_num == 3:
            rec[meas_name_col] = rec[experiment_col] + "_" + rec[meas_name_col]
        new_MagRecs.append(rec)

    pmag.magic_write(meas_file, new_MagRecs, meas_file_type)
    print("results put in ", meas_file)
    # try to extract location/site/sample/specimen info into tables
    con = cb.Contribution(dir_path, custom_filenames={'measurements': meas_file})
    con.propagate_measurement_info()
    if data_model_num == 3:
        _fill_required_codes_in_contribution(con, citation)
    for table in con.tables:
        if table in ['measurements', 'specimens', 'samples', 'sites', 'locations']:
            # add in location name by hand
            if table == 'sites':
                con.tables['sites'].df['location'] = location
            # write_table_to_file leaves out the sample, site and location
            # columns, which are not in the data model 3 measurements table
            con.write_table_to_file(table)

    return True, meas_file



### PMD_magic conversion

def _pmd_header(line):
    """
    Read the specimen name, orientation and bedding from the second line of a PMD file.

    The line holds the specimen name followed by fields written as key=value:
    a (core azimuth), b (core hade), s (bedding strike), d (bedding dip) and
    v (volume), then the date and time, e.g.

        ss0207a   a=282.6   b= 68.5   s=  0.0   d=  0.0   v=11.0E-6m3  06/18/2003 12:00

    Programs write this line differently: names of any length, with no space
    before the first key when the name is long; the Greek letters alpha and
    beta for a and b; and, in files written as "Output from PaleoMac", an
    upper-case V without the unit, followed by a strati= field instead of the
    date and time. The first four values are therefore read by position, as
    a, b, s and d; the keys s and d are checked, so that a blank a or b does not
    shift the values.

    Parameters
    ----------
    line : str
        the second line of the file

    Returns
    ---------
    Tuple : (specimen name, [a, b, s, d] as floats, date, time); date and time
        are empty strings when the line does not end with them

    Raises
    ---------
    ValueError
        if the line does not hold the name and the four values in this order
    """
    number = r'[-+]?(?:\d+\.?\d*|\.\d+)(?:E[-+]?\d+)?'
    fields = list(re.finditer(r'(\S)\s*=\s*(' + number + ')', line, re.I))
    if len(fields) < 4 or [field.group(1).lower() for field in fields[2:4]] != ['s', 'd']:
        raise ValueError('could not read the PMD header line: ' + line.strip())
    # the name ends where the key of the first field begins
    specimen = line[:fields[0].start()].strip()
    if not specimen:
        raise ValueError('no specimen name in the PMD header line: ' + line.strip())
    values = [float(field.group(2)) for field in fields[:4]]
    # date and time follow the volume and its unit, m3
    date_time = re.search(r'm3\s+(\S+)\s+(\S+)\s*$', line)
    date, time = date_time.groups() if date_time else ('', '')
    return specimen, values, date, time


def _pmd_step(label):
    """
    Read the type and value of a demagnetization step from its label in a PMD file.

    Programs label the steps differently. Recognized forms are:
    NRM, or N followed by a number (N000), for the NRM;
    H, M, A, AF or AD followed by a number (H020, M020, A020, AD20) for alternating
    field, in mT;
    T or TD followed by a number (T350, TD350) for thermal, in degrees C;
    a number followed by mT, MT or M (20mT) for alternating field;
    a number followed by C or a degree sign and C (350C) for thermal;
    and a number alone (20), whose type is not given by the label.
    A step of 0 (0, 0mT, H000) is the NRM.

    Parameters
    ----------
    label : str
        the step label as written in the file

    Returns
    ---------
    Tuple : (type, value) where type is 'NRM', 'af', 't' or '' (not given by the
        label) and value is the field in mT or the temperature in degrees C
        (0 for the NRM)

    Raises
    ---------
    ValueError
        if the label is not one of these forms
    """
    text = label.strip().upper()
    # the degree sign, also as written in other code pages and read as Latin-1
    # (the ordinal sign, and o-slash for the degree sign of DOS code page 437)
    for degree in '\xb0\xba\xd8':
        text = text.replace(degree, '')
    # the degree Celsius sign, as one character and in GB 2312 (in upper case)
    text = text.replace('℃', 'C').replace('\xa1\xc6', 'C')
    if text == 'NRM':
        return 'NRM', 0.
    value = r'(\d+\.?\d*|\.\d+)'
    prefix = re.match(r'(N|H|M|AF|AD|A|TD|T)\s*' + value + '$', text)
    suffix = re.match(value + r'\s*(MT|M|C)?$', text)
    if prefix:
        step_type = {'N': 'NRM', 'T': 't', 'TD': 't'}.get(prefix.group(1), 'af')
        number = float(prefix.group(2))
    elif suffix:
        step_type = {'MT': 'af', 'M': 'af', 'C': 't', None: ''}[suffix.group(2)]
        number = float(suffix.group(1))
    else:
        raise ValueError('unknown PMD step label: ' + label.strip())
    if step_type == 'NRM' or number == 0:
        return 'NRM', 0.
    return step_type, number


def pmd(mag_file, dir_path=".", input_dir_path="",
        meas_file="measurements.txt", spec_file='specimens.txt',
        samp_file='samples.txt', site_file="sites.txt", loc_file="locations.txt",
        lat="", lon="", specnum=0, samp_con='1', location="unknown",
        noave=0, meth_code="LP-NO", dmg="", agico_parameters="", step_scale=1):
    """
    converts PMD (Enkin)  format files to MagIC format files

    Parameters
    ----------
    mag_file : str
        input file name, required
    dir_path : str
        working directory, default "."
    input_dir_path : str
        input file directory IF different from dir_path, default ""
    spec_file : str
        output specimen file name, default "specimens.txt"
    samp_file: str
        output sample file name, default "samples.txt"
    site_file : str
        output site file name, default "sites.txt"
    loc_file : str
        output location file name, default "locations.txt"
    lat : float or str
        latitude, default ""
    lon : float or str
        longitude, default ""
    specnum : int
        number of characters to designate a specimen, default 0
    samp_con : str
        sample/site naming convention, default '1', see info below
    location : str
        location name, default "unknown"
    noave : bool
       do not average duplicate measurements, default False (so by default, DO average)
    -ncn NCON: specify naming convention
    meth_code : str
        default "LP-NO"
        e.g. [SO-MAG, SO-SUN, SO-SIGHT, ...]
    dmg : str
       type of demagnetization ('t' or 'af') of every step after the NRM, default "".
       By default the type is read from each step label (H020, A020, 20mT: alternating
       field in mT; T350, 350C: thermal in degrees C). Steps labelled with a number
       alone need dmg, except in files whose column header begins with PAL, where
       they are read as thermal unless dmg is given. When dmg is given it applies to
       every step after the NRM, also to steps whose labels give another type, and a
       warning names those labels; the values are kept as written (mT read as degrees C,
       or the reverse).
    step_scale : float
       factor by which the step values written in the file are multiplied, default 1.
       Some laboratories write thermal steps as alternating field steps (20mT) in tens
       of degrees C; such files are read with dmg='t' and step_scale=10. A first step
       that is thermal and at 30 degrees C or less after scaling is the NRM.
    agico_parameters : str
        for a file exported by AGICO's Remasoft, the orientation parameters
        P1-P4 of the Remasoft project, e.g. "12 90 12 0", default "" (see Info)

    Returns
    ---------
    Tuple : (True or False indicating if conversion was successful, file name written)


    Info
    --------
    The second line of the file gives the core azimuth (a) and hade (b), and the
    bedding strike (s) and dip (d), with the dip to the right of the strike. They
    are written to the samples table as azimuth = a, dip = -b,
    bed_dip_direction = s + 90 and bed_dip = d, the convention under which
    pmag.dogeo and pmag.dotilt reproduce the geographic (Dg, Ig) and tilt-corrected
    (Ds, Is) directions stored in the file.

    Files exported by AGICO's Remasoft with the first line "JR6 file" do not
    hold the orientation in this convention: their a, b, s and d follow from
    the angles entered in Remasoft and its orientation parameters P1-P4, and
    the geographic and tilt-corrected directions stored in the file were
    calculated with the same wrong reading, so they cannot be used as a check.
    A warning is printed for such a file. With agico_parameters="12 90 12 0",
    the parameters of most of these exports we have seen, the orientation is
    recovered: Remasoft writes a = SDec + 180, b = -SInc, s = BDec and d = BInc,
    so azimuth = a - 180, dip = -b - 90 (SInc less 90), bed_dip_direction = s
    and bed_dip = d. Remasoft may export an overturned bed (BInc > 90) as
    s = BDec - 180 and d = 180 - BInc, which cannot be told apart from an
    upright bed, so that its tilt correction is wrong; convert the .rs3 files
    of such specimens with convert_2_magic.rs3. Other parameters, and files
    with another first line, are refused, as their relation is not known.
    Remasoft also writes exports whose first line holds the site's latitude and
    longitude; their a and b are SDec and SInc, which are in this convention
    only if the project had P2 = 0, and they are read as they are.
    An export with a=180, b=0, s=0, d=0, which Remasoft writes when no
    orientation was entered, gets a blank azimuth, dip and bedding, with a
    warning.

    The file is read as UTF-8 or, failing that, as Latin-1, so that any single-byte
    text can be read (a degree sign, alpha and beta for a and b), and lines may
    end with a carriage return, a line feed or both. Measurement lines are found by their four
    numbers in exponential notation (X, Y, Z in Am^2 and the magnetization in A/m),
    which may follow a long step label without a space; a component of exactly zero
    may be written as 0. Other lines are named in a warning.

    Sample naming convention:
        [1] XXXXY: where XXXX is an arbitrary length site designation and Y
            is the single character sample designation.  e.g., TG001a is the
            first sample from site TG001.    [default]
        [2] XXXX-YY: YY sample from site XXXX (XXX, YY of arbitrary length)
        [3] XXXX.YY: YY sample from site XXXX (XXX, YY of arbitrary length)
        [4-Z] XXXX[YYY]:  YYY is sample designation with Z characters from site XXX
        [5] site name = sample name
        [6] site name entered in site_name column in the orient.txt format input file  -- NOT CURRENTLY SUPPORTED
        [7-Z] [XXX]YYY:  XXX is site designation with Z characters from samples  XXXYYY


    """
    input_dir_path, output_dir_path = pmag.fix_directories(input_dir_path, dir_path)
    specnum = - int(specnum)
    samp_con = str(samp_con)
    version_num = pmag.get_version()

    samp_con, Z, message = pmag.parse_samp_con(samp_con)
    if samp_con == "6":
        message = "naming convention option [6] is not supported"
    if message:
        print(message)
        return False, message
    dmg = str(dmg).strip().lower()
    if dmg not in ("", "af", "t"):
        print("dmg must be 't' or 'af', not " + dmg)
        return False, "dmg must be 't' or 'af', not " + dmg
    try:
        step_scale = float(step_scale)
        if step_scale <= 0:
            raise ValueError
    except (TypeError, ValueError):
        print("step_scale must be a positive number")
        return False, "step_scale must be a positive number"

    # format variables
    mag_file = pmag.resolve_file_name(mag_file, input_dir_path)
    meas_file = pmag.resolve_file_name(meas_file, output_dir_path)
    spec_file = pmag.resolve_file_name(spec_file, output_dir_path)
    samp_file = pmag.resolve_file_name(samp_file, output_dir_path)
    site_file = pmag.resolve_file_name(site_file, output_dir_path)

    # parse data
    try:
        with open(mag_file, 'rb') as f:
            raw = f.read()
    except IOError:
        print('mag_file field is required option')
        return False, 'mag_file field is required option'
    # text that is not UTF-8 is read as Latin-1, which accepts every byte; files
    # written on old Macs end their lines with carriage returns alone
    try:
        text = raw.decode('utf-8-sig')
    except UnicodeDecodeError:
        text = raw.decode('latin-1')
    data = text.replace('\r\n', '\n').replace('\r', '\n').split('\n')
    if len(data) < 3:
        print('-W- not a PMD file: ' + mag_file)
        return False, 'not a PMD file: ' + mag_file
    comment = data[0]
    try:
        specimen, (azimuth, hade, strike, bed_dip), date, time = _pmd_header(data[1])
    except ValueError as ex:
        print('-W- ' + str(ex))
        return False, str(ex)
    sample_azimuth, sample_dip = azimuth, -hade
    bed_dip_direction = (strike + 90.) % 360.
    remasoft = comment.strip() == 'JR6 file'
    no_orientation = remasoft and [azimuth, hade, strike, bed_dip] == [180., 0., 0., 0.]
    if no_orientation:
        # nothing was entered in Remasoft: write no orientation rather than 180/0
        print('-W- {}: this PMD file was exported by Remasoft with a=180, b=0, s=0, d=0, which Remasoft writes '
              'when no orientation was entered; azimuth, dip and bedding are left blank. If the sample was '
              'oriented, convert the .rs3 file with convert_2_magic.rs3'.format(specimen))
    elif agico_parameters:
        parameters = str(agico_parameters).replace(',', ' ').split()
        message = ''
        if parameters != ['12', '90', '12', '0']:
            message = ('{}: the orientation of a PMD file exported by Remasoft can be recovered for the orientation '
                       'parameters 12 90 12 0 only (give the four values in quotes), not {}; convert the .rs3 file '
                       'with convert_2_magic.rs3').format(specimen, ' '.join(parameters))
        elif not remasoft:
            message = ('{}: agico_parameters are for PMD files exported by Remasoft whose first line is "JR6 file"; '
                       'this one begins "{}"').format(specimen, comment.strip())
        elif not -180. <= -hade - 90. <= 180.:
            message = '{}: b={:g} gives a dip outside -180 to 180 degrees for 12 90 12 0'.format(specimen, hade)
        if message:
            print('-W- ' + message)
            return False, message
        sample_azimuth, sample_dip = (azimuth - 180.) % 360., -hade - 90.
        bed_dip_direction = strike % 360.
        if bed_dip:
            print('-I- {}: Remasoft may export an overturned bed as its upright equivalent (s = BDec - 180, '
                  'd = 180 - BInc); if the bed is overturned, convert the .rs3 file with '
                  'convert_2_magic.rs3'.format(specimen))
    elif remasoft:
        print('-W- {}: this PMD file was exported by Remasoft, whose header does not give the orientation and '
              'bedding in the PMD convention, so they are written wrongly (and the geographic directions stored '
              'in the file are wrong too). Give agico_parameters (P1-P4 of the Remasoft project; only 12 90 12 0 '
              'is supported), or convert the .rs3 file with convert_2_magic.rs3'.format(specimen))
    SpecRecs, SampRecs, SiteRecs, LocRecs, MeasRecs = [], [], [], [], []
    SpecRec, SampRec, SiteRec, LocRec = {}, {}, {}, {}  # make a  sample record
    if specnum != 0:
        sample = specimen[:specnum]
    else:
        sample = specimen
    site = pmag.parse_site(sample, samp_con, Z)
    SampRec['sample'] = sample
    SampRec['description'] = comment.replace('\t', '').strip()
    if no_orientation:
        SampRec['azimuth'], SampRec['dip'] = '', ''
        SampRec['bed_dip_direction'], SampRec['bed_dip'] = '', ''
    else:
        SampRec['azimuth'] = '{:g}'.format(round(sample_azimuth % 360., 6))  # e.g. 363 is written as 3
        SampRec['dip'] = '%7.1f' % (sample_dip)
        SampRec['bed_dip_direction'] = '%7.1f' % (bed_dip_direction)
        SampRec['bed_dip'] = '{:g}'.format(bed_dip)
    SampRec['site'] = site
    SampRec['citations'] = 'This study'
    if meth_code: SampRec['method_codes'] = meth_code
    else: SampRec['method_codes'] = 'SO-NO'

    SpecRec['specimen'] = specimen
    SpecRec['sample'] = sample
    SpecRec['citations'] = 'This study'

    SiteRec['site'] = site
    SiteRec['location'] = location
    SiteRec['citations'] = 'This study'
    SiteRec['lat'] = lat
    SiteRec['lon'] = lon

    LocRec['location'] = location
    LocRec['citations'] = 'This study'
    LocRec['lat_n'] = lat
    LocRec['lat_s'] = lat
    LocRec['lon_e'] = lon
    LocRec['lon_w'] = lon

    SpecRecs.append(SpecRec)
    SampRecs.append(SampRec)
    SiteRecs.append(SiteRec)
    LocRecs.append(LocRec)

    # The column header (STEP or PAL) is the third line, or comes after further
    # header lines (Slat=, Slon=, ... in files written as "Output from PaleoMac").
    # PAL files label steps with numbers alone, read as thermal unless dmg is given.
    first = 2
    while first < len(data) and data[first].upper().split()[:1] not in (['STEP'], ['PAL']):
        first += 1
    if first == len(data):
        print('-W- no column header (STEP or PAL) in ' + mag_file)
        return False, 'no column header (STEP or PAL) in ' + mag_file
    number_only_type = dmg
    if data[first].upper().split()[0] == 'PAL' and not dmg:
        number_only_type = 't'
        print('-I- steps labelled with a number alone are read as thermal; '
              "set dmg='af' if they are alternating field steps")
    # X, Y and Z (Am^2) and the magnetization (A/m) in exponential notation, with
    # one digit before the decimal point, or two where a value was rounded up
    # (10.00E-10), or a zero without exponent (0, 0.0) where a component is exactly
    # zero; the step label is the text before them. A fifth number in exponential
    # notation means that the zero belongs to the label (NRM 0, T 0)
    exponential = r'[-+]?\d*\.\d+E[-+]?\d+(?!\d)'
    moment = r'(' + exponential + r'|(?<=\s)[-+]?0(?:\.0*)?(?=\s|$))'
    measurement = re.compile(r'\s*'.join([moment] * 4) + r'(?!\s*' + exponential + ')', re.I)
    overridden, cut_labels, previous = [], [], ('', 0.)
    for line in data[first + 1:]:
        line = line.strip('\x1a \t\n')
        if not line:  # blank lines and the end-of-file mark of DOS
            continue
        match = measurement.search(line)
        if not match:
            print('-W- {}: line not read as a measurement: {}'.format(specimen, line))
            continue
        label = line[:match.start()].strip()
        X = [float(match.group(1)), float(match.group(2)), float(match.group(3))]
        # Remasoft drops the minus sign of a component rounded up to 10.00; the
        # geographic direction stored after the magnetization (Dg, Ig) shows it
        stored = re.match(r'\s+([-+]?\d*\.\d+)\s+([-+]?\d*\.\d+)\s', line[match.end():])
        for k in range(3):
            if stored and match.group(k + 1).startswith('10.'):
                misfits = []
                for sign in (1, -1):
                    vector = [sign * x if i == k else x for i, x in enumerate(X)]
                    dec, inc, _ = pmag.cart2dir(vector)
                    misfits.append(pmag.angle(pmag.dogeo(dec, inc, azimuth, -hade),
                                              [float(stored.group(1)), float(stored.group(2))])[0])
                if misfits[1] < 1 < misfits[0]:
                    X[k] = -X[k]
                    print('-W- {}: step {}: {} read as negative, as its stored direction '
                          'requires'.format(specimen, label, match.group(k + 1)))
        if not any(X):  # a moment of zero has no direction
            print('-W- {}: step {} has no moment and is left out'.format(specimen, label))
            continue
        try:
            step_type, treat = _pmd_step(label)
        except ValueError as ex:
            print('-W- ' + str(ex))
            return False, str(ex)
        if step_type != 'NRM':
            if dmg:
                if step_type and step_type != dmg:
                    overridden.append(label)
                step_type = dmg
            elif not step_type:
                step_type = number_only_type
            if not step_type:
                message = ("step label {} does not give the type of demagnetization; "
                           "set dmg to 'af' or 't'").format(label)
                print('-W- ' + message)
                return False, message
        scale_note = ''
        if step_type != 'NRM' and step_scale != 1:
            treat = _scaled_step(treat, step_scale)
            scale_note = 'written as {} in the file; value multiplied by {:g} (step_scale)'.format(label, step_scale)
            if step_type == 't' and not MeasRecs and treat <= ROOM_TEMPERATURE_LIMIT:
                step_type = 'NRM'
                scale_note += '; the first step, at {:g} degrees C, is the NRM'.format(treat)
        if label.endswith('.'):
            cut_labels.append(label)
        if step_type == previous[0] and treat < previous[1]:
            print('-W- {}: step {} follows a step of {:g}; check that its label was not cut '
                  'short (100 written as 10)'.format(specimen, label, previous[1]))
        previous = (step_type, treat)
        meas_type = {'NRM': 'LT-NO', 'af': 'LT-AF-Z', 't': 'LT-T-Z'}[step_type]
        MeasRec = {}
        if date:
            MeasRec['description'] = 'Date: '+date+' '+time
        MeasRec["citations"] = "This study"
        MeasRec['software_packages'] = version_num
        MeasRec["treat_temp"] = '%8.3e' % (273)  # room temp in kelvin
        MeasRec["meas_temp"] = '%8.3e' % (273)  # room temp in kelvin
        MeasRec["quality"] = 'g'
        MeasRec["standard"] = 'u'
        MeasRec["treat_step_num"] = 0
        MeasRec["specimen"] = specimen
        Vec = pmag.cart2dir(X)
        MeasRec["magn_moment"] = '%10.3e' % (Vec[2])  # Am^2
        MeasRec["magn_volume"] = match.group(4)  # A/m
        MeasRec["dir_dec"] = '%7.1f' % (Vec[0])
        MeasRec["dir_inc"] = '%7.1f' % (Vec[1])
        MeasRec["treat_ac_field"] = '0'
        if meas_type == "LT-AF-Z":
            MeasRec["treat_ac_field"] = '%8.3e' % (
                treat*1e-3)  # convert from mT to tesla
        elif meas_type == "LT-T-Z":
            MeasRec["treat_temp"] = '%8.3e' % (
                treat+273.)  # temp in kelvin
        MeasRec['method_codes'] = meas_type
        if scale_note:
            MeasRec['description'] = '; '.join(x for x in (MeasRec.get('description', ''), scale_note) if x)
        MeasRecs.append(MeasRec)
    if not MeasRecs:
        print('-W- no measurements in ' + mag_file)
        return False, 'no measurements in ' + mag_file
    if cut_labels:
        print('-W- {}: labels cut at the decimal point: {}; the decimals are lost (2.5 may be '
              'written as 2.) and the steps are too low'.format(specimen, ', '.join(cut_labels)))
    if overridden:
        print("-W- {}: steps {} read as {} because dmg='{}'".format(
            specimen, ', '.join(overridden), {'af': 'alternating field', 't': 'thermal'}[dmg], dmg))

    con = cb.Contribution(output_dir_path, read_tables=[])

    MeasOuts = pmag.measurements_methods3(MeasRecs, noave)
    _fill_required_codes(SpecRecs, SampRecs, MeasOuts)
    con.add_magic_table_from_data(dtype='specimens', data=SpecRecs)
    con.add_magic_table_from_data(dtype='samples', data=SampRecs)
    con.add_magic_table_from_data(dtype='sites', data=SiteRecs)
    con.add_magic_table_from_data(dtype='locations', data=LocRecs)
    con.add_magic_table_from_data(dtype='measurements', data=MeasOuts)

    con.tables['specimens'].write_magic_file(custom_name=spec_file,dir_path=dir_path)
    con.tables['samples'].write_magic_file(custom_name=samp_file,dir_path=dir_path)
    con.tables['sites'].write_magic_file(custom_name=site_file,dir_path=dir_path)
    con.tables['locations'].write_magic_file(custom_name=loc_file,dir_path=dir_path)
    con.tables['measurements'].write_magic_file(custom_name=meas_file,dir_path=dir_path)

    return True, meas_file


### Rennes conversion

# the step codes of the Geosciences Rennes format, as its file header lists them: the treatment,
# the MagIC code for the axes of an AF step (written after LT-AF-Z) and a description
_RENNES_STEP_CODES = {
    'N0': ('LT-NO', '', 'NRM'),
    'D+': ('LT-T-Z', '', 'heated with the specimen along +Z in the furnace (MMTD)'),
    'D-': ('LT-T-Z', '', 'heated with the specimen along -Z in the furnace (MMTD)'),
    'F+': ('LT-AF-Z', 'LT-AF-Z-XZY', 'three-axis AF, coil sequence X, Z, Y'),
    'F-': ('LT-AF-Z', 'LT-AF-Z-YZX', 'three-axis AF, coil sequence Y, Z, X'),
    'FX': ('LT-AF-Z', 'LT-AF-Z-X', 'AF along X only'),
    'FY': ('LT-AF-Z', 'LT-AF-Z-Y', 'AF along Y only'),
    'FZ': ('LT-AF-Z', 'LT-AF-Z-Z', 'AF along Z only'),
    'FG': ('LT-AF-Z', '', 'FX, FY and FZ combined to remove a GRM (calculated, not measured)'),
}
_RENNES_MAGNETOMETERS = {
    'C1': '2G magnetometer, one measurement between two zeros',
    'C4': '2G magnetometer, four measurements between two zeros',
    'Mo': 'Molspin spinner, 6 positions',
    'Ja': 'JR6A spinner, automated mode',
    'J2': 'JR6/JR5 spinner, 2 positions',
}


def _rennes_value(text):
    """A number from a Rennes column, None for '--' or n.d."""
    try:
        return float(text)
    except (TypeError, ValueError):
        return None


def _rennes_blocks(text):
    """The specimen blocks of a Rennes file, each as (header dict, list of step dicts)."""
    blocks = []
    for block in re.split(r'-+\s*Parameters sample & data\s*-+', text)[1:]:
        lines = block.splitlines()
        head, steps, in_steps = {}, [], False
        for line in lines:
            if not line.strip():
                continue
            if line.strip().startswith('Step code'):
                in_steps = True
                continue
            if in_steps:
                parts = line.split()
                if len(parts) < 11 or _rennes_value(parts[0]) is None:
                    continue
                steps.append({'step': float(parts[0]), 'code': parts[1],
                              'moment': _rennes_value(parts[2]), 'volume': _rennes_value(parts[3]),
                              'mass': _rennes_value(parts[4]),
                              'Dsp': _rennes_value(parts[5]), 'Isp': _rennes_value(parts[6]),
                              'Dge': _rennes_value(parts[7]), 'Ige': _rennes_value(parts[8]),
                              'Dtc': _rennes_value(parts[9]), 'Itc': _rennes_value(parts[10]),
                              'q': parts[11],
                              'magnetometer': parts[12] if len(parts) > 12 else '',
                              'K': _rennes_value(parts[13]) if len(parts) > 13 else None})
                continue
            # header lines hold one or more "key : value" pairs
            for key, pattern in (('Site', r'^\s*Site\s*:\s*(\S+)'), ('Sample', r'^\s*Sample\s*:\s*(\S+)'),
                                 ('Specimen', r'^\s*Specimen\s*:\s*(\S+)'),
                                 ('Volume', r'Volume\s*:\s*(\S+)'), ('Mass', r'masse\s*:\s*(\S+)'),
                                 ('Lat', r'Lat\s*:\s*(\S+)'), ('Long', r'Long\s*:\s*(\S+)'),
                                 ('Elevation', r'Elevation\s*:\s*(\S+)'),
                                 ('Sampling date', r'Sampling date\s*:\s*(\d+)\s+(\d+)\s+(\d+)'),
                                 ('Sampling time', r'Sampling time UTM\s*:\s*(\d+)\s+(\d+)'),
                                 ('azimuth mag', r'azimuth mag\s*:\s*(\S+)'),
                                 ('IGRF declination', r'IGRF\s+Declination\s*:\s*(\S+)'),
                                 ('azimuth sun', r'azimuth sun\s*:\s*(\S+)'),
                                 ('Local declination', r'Local Declination\s*:\s*(\S+)'),
                                 ('Orientation', r'Orientation\s*:\s*"?([^"]*)"?'),
                                 ('core azimuth', r'core azimuth\s*:\s*(\S+)'), ('core dip', r'core dip\s*:\s*(\S+)'),
                                 ('Strike bedding', r'Strike bedding\s*:\s*(\S+)'),
                                 ('Dip bedding', r'Dip bedding\s*:\s*(\S+)'),
                                 ('Formation', r'Formation\s*:\s*"?([^"]*)"?'), ('Age', r'^\s*Age\s*:\s*"?([^"]*)"?'),
                                 ('Lithology', r'Lithology\s*:\s*"?([^"]*)"?'),
                                 ('Locality', r'Locality\s*:\s*"?([^"]*)"?'),
                                 ('Observation', r'Observation\s*:\s*"?([^"]*)"?'),
                                 ('dc field', r'dc applied magnetic field\s*:\s*(\S+)')):
                match = re.search(pattern, line)
                if match and key not in head:
                    head[key] = match.groups() if len(match.groups()) > 1 else match.group(1).strip()
        blocks.append((head, steps))
    return blocks


def rennes(mag_file, dir_path=".", input_dir_path="",
           meas_file="measurements.txt", spec_file="specimens.txt",
           samp_file="samples.txt", site_file="sites.txt", loc_file="locations.txt",
           location="unknown", lat="", lon="", meth_code="", instrument="", user="",
           tolerance=0.5):
    """
    Convert files of the paleomagnetic laboratory of Geosciences Rennes to MagIC format files.

    A Rennes file holds one or more specimen blocks, each starting with
    "--------------  Parameters sample & data   ----------------". The block
    names the site, sample and specimen, gives the volume (cm3) and mass, the
    site coordinates, the magnetic and sun compass azimuths with their
    declinations, the AGICO orientation code, the core azimuth and dip, the
    bedding strike and dip, the formation, age, lithology and locality, and
    then one row per step::

        Step code Mag(Am2) A/m Am2/kg Dsc Isc Dis Iis Dtc Itc q Mag K

    with the direction in specimen (sc), in situ (is) and tilt-corrected (tc)
    coordinates, and the magnetometer used (Mag).

    Parameters
    ----------
    mag_file : str or list of str
        input file name, or a list of file names
    dir_path : str
        output directory, default "."
    input_dir_path : str
        input file directory IF different from dir_path, default ""
    meas_file, spec_file, samp_file, site_file, loc_file : str
        output file names, default "measurements.txt", "specimens.txt",
        "samples.txt", "sites.txt", "locations.txt"
    location : str
        location name, default "unknown"
    lat, lon : float or str
        site coordinates for blocks that give none, default ""
    meth_code : str
        colon-delimited sample orientation method codes, default "" (written
        as SO-NO); the magnetic and sun compass azimuths in the file go to the
        sample's description
    instrument : str
        instrument code for the measurements, default "" (the magnetometer
        named in the Mag column goes to each measurement's description)
    user : str
        analyst, default ""
    tolerance : float
        largest angle in degrees allowed between the in situ (or
        tilt-corrected) directions in the file and those calculated from the
        converted orientation (or bedding), default 0.5

    Returns
    ---------
    Tuple : (True or False indicating if conversion was successful, file name written or message)

    Info
    --------
    Steps:
        The step codes are those the file header lists: N0 the NRM; D+ and D-
        thermal steps (the specimen is turned along +Z or -Z in the furnace
        between steps); F+ and F- three-axis AF with the two coil sequences;
        FX, FY and FZ AF along one axis, and FG those combined to remove a
        GRM. Thermal steps are in degrees C and AF steps in mT. AF steps get
        LT-AF-Z and the MagIC code of their axes: LT-AF-Z-XZY (F+),
        LT-AF-Z-YZX (F-), LT-AF-Z-X, -Y, -Z (FX, FY, FZ); FG gets LT-AF-Z
        only. Every row is kept, so FX, FY and FZ at the same field are three
        measurements. The paleointensity codes (R, V, P) are not converted: a
        file with them stops with a message.

    Units:
        magn_moment is the Mag(Am2) column; magn_volume (A/m) and magn_mass
        (Am2/kg) are written where the file gives them. The susceptibility
        column (K) is not converted. The q column is not documented in the
        file header: a value other than 0 is written to the measurement's
        description.

    Orientation:
        The AGICO code A<P1>_<P2>_<P3>_<P4> gives the orientation parameters,
        read as in rs3: the core azimuth is that of the P3 o'clock direction,
        the core dip that of the frontal side (P2 = 0) or the plunge of the
        core axis (P2 = 90), the fiducial mark (the specimen X axis) is at P1
        o'clock, and the bedding is a strike (P4 = 90, dip direction = strike
        + 90) or a dip direction (P4 = 0). A bedding dip of 0 is read as no
        bedding. The in situ and tilt-corrected directions in the file are
        recalculated from the converted orientation with pmag.dogeo and
        pmag.dotilt, and a file that differs by more than tolerance is not
        converted.

    Names:
        The site, sample and specimen are the names in the block.
    """
    version_num = pmag.get_version()
    input_dir_path, output_dir_path = pmag.fix_directories(input_dir_path, dir_path)
    files = [mag_file] if isinstance(mag_file, str) else list(mag_file)
    MeasRecs, SpecRecs, SampRecs, SiteRecs = [], [], [], []
    orientations, site_names, specimens = {}, [], []
    for name in files:
        path = pmag.resolve_file_name(name, input_dir_path)
        file_name = os.path.basename(path)
        if not os.path.isfile(path):
            message = '{}: no such file'.format(path)
            print(message)
            return False, message
        with open(path, encoding='latin-1') as finput:
            blocks = _rennes_blocks(finput.read())
        if not blocks:
            message = '{}: no "Parameters sample & data" block; not a Rennes file'.format(file_name)
            print(message)
            return False, message
        with_susceptibility = []
        for head, steps in blocks:
            specimen, sample, site = head.get('Specimen'), head.get('Sample'), head.get('Site')
            if not (specimen and sample and site):
                message = '{}: a block without its site, sample and specimen names'.format(file_name)
                print(message)
                return False, message
            if specimen in specimens:
                message = '{}: specimen {} is in the files twice'.format(file_name, specimen)
                print(message)
                return False, message
            specimens.append(specimen)
            if not steps:
                print('-W- {}: specimen {} has no measurements and is left out'.format(file_name, specimen))
                continue
            unknown = sorted(set(s['code'] for s in steps) - set(_RENNES_STEP_CODES))
            if unknown:
                message = ('{}: specimen {} has step codes {} that are not converted (only N0, D+/D-, '
                           'F+/F-, FX/FY/FZ and FG are)').format(file_name, specimen, ', '.join(unknown))
                print(message)
                return False, message

            # orientation, from the AGICO code, checked against the in situ directions in the file
            code = re.search(r'A(\d+)_(\d+)_(\d+)_(\d+)', head.get('Orientation', ''))
            if not code:
                message = '{}: specimen {} has no AGICO orientation code ({})'.format(
                    file_name, specimen, head.get('Orientation', ''))
                print(message)
                return False, message
            P1, P2, P3, P4 = [int(p) for p in code.groups()]
            if P1 not in (12, 3, 6, 9) or P3 not in (12, 3, 6, 9) or P2 not in (0, 90) or P4 not in (0, 90):
                message = '{}: AGICO orientation code {} is not supported'.format(file_name, code.group(0))
                print(message)
                return False, message
            try:
                core_azimuth, core_dip = float(head['core azimuth']), float(head['core dip'])
            except (KeyError, ValueError):
                message = '{}: specimen {} has no core azimuth and dip'.format(file_name, specimen)
                print(message)
                return False, message
            azimuth = (core_azimuth - 30. * P3) % 360.
            dip = core_dip - 90. if P2 == 90 else -core_dip
            rotation_note = ''
            if P1 == 6:
                azimuth, dip = (azimuth + 180.) % 360., -dip
            elif P1 in (3, 9):
                rotation_note = ('declination in specimen coordinates rotated by {:.0f} degrees from the fiducial '
                                 'mark to the 12 o\'clock line of the core (AGICO P1 = {})').format(30. * P1, P1)
                print('-W- {}: {}'.format(file_name, rotation_note))
                for step in steps:
                    if step['Dsp'] is not None:
                        step['Dsp'] = (step['Dsp'] + 30. * P1) % 360.
            oriented = [s for s in steps if None not in (s['Dsp'], s['Isp'], s['Dge'], s['Ige'])]
            if oriented:
                calculated = [pmag.dogeo(s['Dsp'], s['Isp'], azimuth, dip) for s in oriented]
                misfit = np.max(pmag.angle(np.array(calculated), np.array([[s['Dge'], s['Ige']] for s in oriented])))
                if misfit > tolerance:
                    message = ('{}: specimen {}: in situ directions calculated from the orientation differ from '
                               'those in the file by up to {:.1f} degrees ({})').format(
                                   file_name, specimen, misfit, code.group(0))
                    print(message)
                    return False, message
            bed_dip_direction, bed_dip = "", ""
            strike, bedding_dip = _rennes_value(head.get('Strike bedding')), _rennes_value(head.get('Dip bedding'))
            if bedding_dip:
                bed_dip = bedding_dip
                bed_dip_direction = (strike + 90.) % 360. if P4 == 90 else strike % 360.
                tilted = [s for s in steps if None not in (s['Dge'], s['Ige'], s['Dtc'], s['Itc'])]
                if tilted:
                    calculated = [pmag.dotilt(s['Dge'], s['Ige'], bed_dip_direction, bed_dip) for s in tilted]
                    misfit = np.max(pmag.angle(np.array(calculated), np.array([[s['Dtc'], s['Itc']] for s in tilted])))
                    if misfit > tolerance:
                        message = ('{}: specimen {}: tilt-corrected directions calculated from the bedding differ '
                                   'from those in the file by up to {:.1f} degrees (P4 = {})').format(
                                       file_name, specimen, misfit, P4)
                        print(message)
                        return False, message

            # samples and sites
            if sample not in orientations:
                orientations[sample] = (azimuth, dip, bed_dip_direction, bed_dip)
                SampRec = {'sample': sample, 'site': site, 'citations': 'This study',
                           'azimuth': '%7.1f' % azimuth, 'dip': '%7.1f' % dip,
                           'method_codes': meth_code if meth_code else 'SO-NO'}
                if bed_dip != "":
                    SampRec['bed_dip_direction'] = '%7.1f' % bed_dip_direction
                    SampRec['bed_dip'] = '%7.1f' % bed_dip
                compass = []
                if head.get('azimuth mag'):
                    compass.append('magnetic compass azimuth {} (IGRF declination {})'.format(
                        head['azimuth mag'], head.get('IGRF declination', 'n.d.')))
                if head.get('azimuth sun'):
                    compass.append('sun compass azimuth {} (local declination {})'.format(
                        head['azimuth sun'], head.get('Local declination', 'n.d.')))
                if compass:
                    SampRec['description'] = '; '.join(compass)
                if head.get('Sampling date'):
                    year, month, day = [int(v) for v in head['Sampling date']]
                    hour, minute = [int(v) for v in head.get('Sampling time', (0, 0))]
                    SampRec['timestamp'] = '{:04d}-{:02d}-{:02d}T{:02d}:{:02d}:00Z'.format(
                        year, month, day, hour, minute)
                if user:
                    SampRec['analysts'] = user
                SampRecs.append(SampRec)
            elif orientations[sample] != (azimuth, dip, bed_dip_direction, bed_dip):
                print('-W- specimen {} has a different orientation or bedding from an earlier specimen of '
                      'sample {}; the sample keeps the first'.format(specimen, sample))
            if site not in site_names:
                site_names.append(site)
                SiteRec = {'site': site, 'location': location, 'citations': 'This study',
                           'lat': head['Lat'] if _rennes_value(head.get('Lat')) is not None else lat,
                           'lon': head['Long'] if _rennes_value(head.get('Long')) is not None else lon}
                if _rennes_value(head.get('Elevation')):
                    SiteRec['elevation'] = head['Elevation']  # above sea level, in m
                notes = ['{}: {}'.format(key, head[key]) for key in ('Formation', 'Age', 'Lithology', 'Locality')
                         if head.get(key) and head[key].lower() not in ('none', 'n.d', 'n.d.')]
                if notes:
                    SiteRec['description'] = '; '.join(notes)
                SiteRecs.append(SiteRec)

            if any(step['K'] for step in steps):
                with_susceptibility.append(specimen)

            # measurements
            rows = []
            for step in steps:
                meas_type, axes_code, note = _RENNES_STEP_CODES[step['code']]
                if step['moment'] is None or step['Dsp'] is None or step['Isp'] is None:
                    message = '{}: specimen {}: step {} {} could not be read'.format(
                        file_name, specimen, step['step'], step['code'])
                    print(message)
                    return False, message
                MeasRec = {'specimen': specimen, 'citations': 'This study', 'software_packages': version_num,
                           'treat_temp': '%8.3e' % 273, 'meas_temp': '%8.3e' % 273, 'treat_ac_field': '0',
                           'quality': 'g', 'standard': 'u', 'method_codes': meas_type,
                           'magn_moment': '%10.3e' % step['moment'],
                           'dir_dec': '%7.1f' % step['Dsp'], 'dir_inc': '%7.1f' % step['Isp']}
                if meas_type == 'LT-T-Z':
                    MeasRec['treat_temp'] = '%8.3e' % (step['step'] + 273.)     # degrees C to kelvin
                elif meas_type == 'LT-AF-Z':
                    MeasRec['treat_ac_field'] = '%8.3e' % (step['step'] * 1e-3)  # mT to tesla
                if step['volume'] is not None:
                    MeasRec['magn_volume'] = '%10.3e' % step['volume']
                if step['mass'] is not None:
                    MeasRec['magn_mass'] = '%10.3e' % step['mass']
                notes = ['{} ({})'.format(note, step['code'])]
                if step['q'] not in ('0', '--'):
                    # the q column is not documented in the file header; it is kept, not interpreted
                    notes.append('q = {} in the file'.format(step['q']))
                if step['magnetometer']:
                    notes.append(_RENNES_MAGNETOMETERS.get(step['magnetometer'], 'magnetometer ' + step['magnetometer']))
                if rotation_note:
                    notes.append(rotation_note)
                MeasRec['description'] = '; '.join(notes)
                if instrument:
                    MeasRec['instrument_codes'] = instrument
                if user:
                    MeasRec['analysts'] = user
                MeasRec['axes'] = axes_code
                rows.append(MeasRec)
            types = [row['method_codes'] for row in rows]
            protocols = [code for meas_type, code in (('LT-T-Z', 'LP-DIR-T'), ('LT-AF-Z', 'LP-DIR-AF'))
                         if meas_type in types] or ['LP-NO']
            experiment = specimen + '_' + '_'.join(protocols)
            for k, MeasRec in enumerate(rows):
                axes_code = MeasRec.pop('axes')
                MeasRec['method_codes'] = ':'.join([MeasRec['method_codes']] + ([axes_code] if axes_code else [])
                                                   + protocols)
                MeasRec['experiment'] = experiment
                MeasRec['measurement'] = '{}-{}'.format(experiment, k + 1)
                MeasRec['treat_step_num'] = str(k + 1)
                MeasRec['sequence'] = str(len(MeasRecs) + 1)
                MeasRecs.append(MeasRec)
            SpecRec = {'specimen': specimen, 'sample': sample, 'citations': 'This study',
                       'experiments': experiment, 'method_codes': ':'.join(protocols)}
            volume_cc = _rennes_value(head.get('Volume'))
            if volume_cc:
                SpecRec['volume'] = '%10.3e' % (volume_cc * 1e-6)                  # cm3 to m3
            mass_g = _rennes_value(head.get('Mass'))
            if mass_g:
                SpecRec['weight'] = '%10.3e' % (mass_g * 1e-3)                     # g to kg
            if user:
                SpecRec['analysts'] = user
            SpecRecs.append(SpecRec)
        if with_susceptibility:
            print('-W- {}: the susceptibility column (K) is not converted ({} of {} specimens have values)'.format(
                file_name, len(with_susceptibility), len(blocks)))

    if not MeasRecs:
        print('no measurements found in the Rennes files')
        return False, 'no measurements found in the Rennes files'

    LocRec = {'location': location, 'citations': 'This study'}
    site_lats = [float(rec['lat']) for rec in SiteRecs if str(rec['lat']).strip() != ""]
    site_lons = [float(rec['lon']) for rec in SiteRecs if str(rec['lon']).strip() != ""]
    if site_lats and site_lons:
        LocRec['lat_n'], LocRec['lat_s'] = max(site_lats), min(site_lats)
        LocRec['lon_e'], LocRec['lon_w'] = max(site_lons), min(site_lons)

    con = cb.Contribution(output_dir_path, read_tables=[])
    _fill_required_codes(SpecRecs, SampRecs, MeasRecs)
    con.add_magic_table_from_data(dtype='specimens', data=SpecRecs)
    con.add_magic_table_from_data(dtype='samples', data=SampRecs)
    con.add_magic_table_from_data(dtype='sites', data=SiteRecs)
    con.add_magic_table_from_data(dtype='locations', data=[LocRec])
    con.add_magic_table_from_data(dtype='measurements', data=MeasRecs)
    for table, name in (('specimens', spec_file), ('samples', samp_file), ('sites', site_file),
                        ('locations', loc_file), ('measurements', meas_file)):
        con.tables[table].write_magic_file(custom_name=name, dir_path=output_dir_path)
    return True, meas_file


### RS3_magic conversion

def _rs3_number(text):
    """
    Return a fixed-width field of an .rs3 file as a float, or None if it is blank.
    """
    text = text.strip()
    return float(text) if text else None


def _rs3_read_file(rs3_file):
    """
    Read one Remasoft .rs3 file (one specimen).

    Parameters
    ----------
    rs3_file : str
        full path of the file

    Returns
    ---------
    head : dict
        header fields as strings, keyed by the names in the first line of the
        file (Name, Site, Latitude, Longitude, Height, Rock, Age, Fm, SDec,
        SInc, BDec, BInc, FDec, FInc, P1, P2, P3, P4, Note); empty where blank;
        and 'Step unit', the unit in the heading of the step column of the
        third line (Step[mT], Step[°C]), empty when it is blank (Step[ ])
    steps : list of dicts
        measurement rows: ID (N, T, A or M), Step and M (as written in the file),
        and Dsp, Isp, Dge, Ige, Dtc, Itc, Dfc, Ifc, Prec as floats or None
    fits : list of dicts
        interpretations stored by Remasoft: ID (C for a line, G for a great
        circle), name, Limit1, Limit2, flag (the letters written after the
        second limit: O, A or OA), note, and the same direction fields as
        steps, with Prec holding the MAD
    """
    # Remasoft writes a single-byte Windows encoding; a file saved again as
    # UTF-8 is read as UTF-8, so that the degree sign stays one character and
    # the fixed-width columns line up
    with open(rs3_file, 'rb') as f:
        raw = f.read()
    try:
        text = raw.decode('utf-8')
    except UnicodeDecodeError:
        text = raw.decode('latin-1')
    lines = [line.rstrip('\r\n') for line in text.lstrip('\ufeff').splitlines()]
    if len(lines) < 3 or not lines[0].startswith('Name') or not lines[2].startswith('ID'):
        raise ValueError('{} is not a Remasoft .rs3 file'.format(rs3_file))
    # header values are left-aligned under the field names of the first line
    names = lines[0].split()
    starts, position = [], 0
    for name in names:
        position = lines[0].index(name, position)
        starts.append(position)
        position += len(name)
    head = {}
    for k, name in enumerate(names):
        end = starts[k + 1] if k + 1 < len(names) else None
        head[name] = lines[1][starts[k]:end].strip()
    # The orientation fields (SDec ... P4) are numbers. In a header whose values
    # were written a character or more off their field names, the fixed-width
    # slices split them (P1-P4 "12 90 12 90" read as "2 9", "0 1", ...). The
    # numbers are then read in order from the part of the line that begins with
    # the field Fm: a formation written there (letters) is left out, and the
    # numbers that follow it are the orientation fields, ten when all are
    # given, eight without the fold axis (FDec, FInc), six without the bedding
    # too; what follows them is the note. If they cannot be read in this way the
    # file is not read. The directions stored in the file still check the
    # orientation read (see rs3).
    orientation = ['SDec', 'SInc', 'BDec', 'BInc', 'FDec', 'FInc', 'P1', 'P2', 'P3', 'P4']
    if all(name in head for name in orientation) and any(
            head[name] and not _is_number(head[name]) for name in orientation):
        first = starts[names.index('Fm')] if 'Fm' in names else starts[names.index('SDec')] - 3
        tokens = lines[1][first:].split()
        formation = []
        while tokens and not _is_number(tokens[0]):
            formation.append(tokens.pop(0))
        numbers = []
        while tokens and _is_number(tokens[0]):
            numbers.append(tokens.pop(0))
        layouts = {10: orientation, 8: orientation[:4] + orientation[6:], 6: orientation[:2] + orientation[6:]}
        if len(numbers) not in layouts:
            raise ValueError('{}: the orientation fields of the header are not in their columns and cannot be '
                             'read in order: {}'.format(rs3_file, lines[1].strip()))
        for name in orientation:
            head[name] = ''
        for name, token in zip(layouts[len(numbers)], numbers):
            head[name] = token
        if 'Fm' in head:
            head['Fm'] = ' '.join(formation)
        if 'Note' in head:
            head['Note'] = ' '.join(tokens)
        head['shifted header'] = True
    # data rows are fixed width: label and moment end at column 27, followed by
    # nine fields of six characters, the susceptibility, and the limits and
    # note under their names in the third line
    direction_keys = ['Dsp', 'Isp', 'Dge', 'Ige', 'Dtc', 'Itc', 'Dfc', 'Ifc', 'Prec']
    # the unit of the steps, in the heading of the step column; the ordinal
    # sign some encodings put in place of the degree sign is read as one
    unit = re.match(r'ID\s+Step\[([^\]]*)\]', lines[2])
    head['Step unit'] = unit.group(1).replace('\xba', '\xb0').strip() if unit else ''
    limit1_start, limit2_start = lines[2].index('Limit1'), lines[2].index('Limit2')
    note_start = lines[2].index('Note')
    steps, fits = [], []
    for line in lines[3:]:
        if not line.strip():
            continue
        row = {'ID': line[:2].strip()}
        label = line[2:27].split()
        for k, key in enumerate(direction_keys):
            row[key] = _rs3_number(line[27 + 6 * k:33 + 6 * k])
        row['K'] = line[81:limit1_start].strip()
        if row['ID'] in ('C', 'G'):
            row['name'] = ' '.join(label[:-1]) if len(label) > 1 else ' '.join(label)
            limit1 = line[limit1_start:limit2_start].split()
            limit2 = line[limit2_start:note_start].split()
            if len(limit1) != 1 or not limit2:
                raise ValueError('{}: interpretation without limits: {}'.format(rs3_file, line))
            row['Limit1'], row['Limit2'] = limit1[0], limit2[0]
            row['flag'] = ''.join(limit2[1:])
            row['note'] = line[note_start:].strip()
            fits.append(row)
        else:
            if len(label) != 2:
                raise ValueError('{}: unexpected measurement row: {}'.format(rs3_file, line))
            row['Step'], row['M'] = label
            steps.append(row)
    return head, steps, fits


def _rs3_limit(label, bare_unit=''):
    """
    Convert a Remasoft fit limit ('NRM', '35mT', '300°C') to MagIC units.

    Parameters
    ----------
    label : str
        the limit as written in the file
    bare_unit : str
        unit ('mT' or 'C') of a limit written as a number alone ('35'),
        default '': such a limit is not understood

    Returns
    ---------
    Tuple : (number as written, value in tesla or kelvin, 'T' or 'K');
        (0, None, '') for 'NRM'
    """
    if label == 'NRM':
        return 0., None, ''
    if bare_unit and re.match(r'(\d+\.?\d*|\.\d+)$', label):
        label += bare_unit
    try:
        if label.endswith('mT'):
            number = float(label[:-2])
            return number, number * 1e-3, 'T'
        if label.endswith('C'):
            # the degree sign, or the ordinal sign some encodings put in its place
            number = float(label[:-1].rstrip('\xb0\xba '))
            return number, number + 273., 'K'
    except ValueError:
        pass
    raise ValueError('fit limit {} not understood'.format(label))


def _rs3_limit_type(number, value, unit, step_values):
    """
    Give a Remasoft fit limit the type of the step it names. Remasoft can write
    a limit at an AF step with the degree sign ('20°C' for the step at 20 mT):
    a limit that is not among the steps of its own type, but is among those of
    the other type, takes that type.

    Parameters
    ----------
    number : float
        the limit as written in the file, from _rs3_limit
    value : float or None
        the limit in tesla or kelvin, from _rs3_limit
    unit : str
        'T', 'K' or '' (the NRM), from _rs3_limit
    step_values : dict
        {'T': AF steps in mT, 'K': thermal steps in °C} of the specimen, as sets

    Returns
    ---------
    Tuple : (value in tesla or kelvin, 'T', 'K' or '', True if the type changed)
    """
    other = {'T': 'K', 'K': 'T'}.get(unit)
    if not other or number in step_values[unit] or number not in step_values[other]:
        return value, unit, False
    if other == 'T':
        return number * 1e-3, 'T', True
    return number + 273., 'K', True


def _rs3_limit_label(number, unit):
    """a fit limit with its unit, e.g. '20 mT' or '400 °C'"""
    return '{:g} {}'.format(number, {'T': 'mT', 'K': '\xb0C'}[unit])


def _scaled_step(value, scale):
    """
    A step value multiplied by a scale factor, rounded to 6 decimals so that a
    step and a fit limit written alike give the same number.
    """
    return round(float(value) * scale, 6)


ROOM_TEMPERATURE_LIMIT = 30.  # degrees C: a first thermal step at or below it is the NRM


def _rs3_average_repeats(rows):
    """
    Average consecutive measurement records of the same step (same treatment
    code, temperature and field) as a vector mean.

    Parameters
    ----------
    rows : list of dicts
        measurement records of one specimen, with method_codes holding the
        treatment code only, and dir_dec, dir_inc and magn_volume

    Returns
    ---------
    list of dicts : the records, with each run of repeats replaced by its
        last record carrying the mean direction, the mean magnitude, dir_csd,
        a description and averaged=True (for the DE-VM method code)
    """
    def step_key(row):
        return row['method_codes'], row['treat_temp'], row['treat_ac_field']
    out, k = [], 0
    while k < len(rows):
        j = k
        while j + 1 < len(rows) and step_key(rows[j + 1]) == step_key(rows[k]):
            j += 1
        if j == k:
            out.append(rows[k])
        else:
            group = rows[k:j + 1]
            vectors = [[float(r['dir_dec']), float(r['dir_inc']), float(r['magn_volume'])] for r in group]
            mean_dir, R = pmag.vector_mean(vectors)
            fpars = pmag.fisher_mean([v[:2] for v in vectors])
            rec = dict(group[-1])
            rec['dir_dec'] = '%7.1f' % (mean_dir[0])
            rec['dir_inc'] = '%7.1f' % (mean_dir[1])
            rec['magn_volume'] = '%8.3e' % (R / len(group))
            rec['dir_csd'] = '%7.1f' % (fpars['csd'])
            rec['description'] = '; '.join(
                [d for d in (rec.get('description', ''), 'average of {} measurements'.format(len(group))) if d])
            rec['averaged'] = True
            out.append(rec)
        k = j + 1
    return out


_RS3_LINE_CODES = {'free': 'DE-BFL', 'anchored': 'DE-BFL-A', 'origin': 'DE-BFL-O'}
_RS3_LINE_NAMES = {'free': 'free line', 'anchored': 'line anchored to the origin',
                   'origin': 'free line with the origin as a point'}


def _rs3_line_calculations(steps, fit, angle_tolerance=0.2, mad_tolerance=0.11):
    """
    Which principal component calculations give a stored line (Kirschvink, 1980).

    The line is recalculated with pmag.domean in specimen coordinates from the
    steps between its limits as a free line (DE-BFL), a line anchored to the
    origin (DE-BFL-A), and a free line with the origin added as a point
    (DE-BFL-O).

    Returns
    ---------
    dict of calculation ('free', 'anchored', 'origin') to (angle between the
    calculated and stored lines in degrees, whatever their sense, and the
    calculated MAD), and the list of calculations that give the stored
    direction within angle_tolerance and the stored MAD (Prec) within
    mad_tolerance (MADs are written to 0.1 degree)
    """
    results, matches = {}, []
    for mode, code in _RS3_LINE_CODES.items():
        block = [[k, s['Dsp'], s['Isp'], float(s['M']), 1, 'g'] for k, s in enumerate(steps)]
        mpars = pmag.domean(block, 0, len(block) - 1, code)
        misfit = pmag.angle([mpars['specimen_dec'], mpars['specimen_inc']], [fit['Dsp'], fit['Isp']])[0]
        misfit = min(misfit, 180. - misfit)
        mad = float(mpars['specimen_mad'])
        results[mode] = (misfit, mad)
        if misfit <= angle_tolerance and abs(mad - fit['Prec']) <= mad_tolerance:
            matches.append(mode)
    return results, matches


def rs3(mag_file="", dir_path=".", input_dir_path="",
        meas_file="measurements.txt", spec_file="specimens.txt",
        samp_file="samples.txt", site_file="sites.txt", loc_file="locations.txt",
        specnum=0, samp_con='1', location="unknown", lat="", lon="",
        noave=True, meth_code="", instrument="", user="",
        interpretations=True, tolerance=0.5, m_rows="", specname=False,
        step_type="", step_scale=1, af_offset=0):
    """
    Convert Remasoft .rs3 files to MagIC format files.

    Remasoft 3.0 (Chadima and Hrouda, 2006) is the AGICO program for viewing and
    analyzing demagnetization data. It was written for the JR5 and JR6 spinner
    magnetometers and also imports other formats (e.g. 2G binary, PMD). An
    .rs3 file holds one specimen: the sample orientation, the demagnetization
    steps in specimen and geographic (and, with bedding, tilt-corrected)
    coordinates, and any line and great-circle fits that were saved in the
    program.

    Parameters
    ----------
    mag_file : str or list of str
        input file name, or a list of file names; default "" converts every
        .rs3 file in input_dir_path
    dir_path : str
        working directory, default "."
    input_dir_path : str
        input file directory IF different from dir_path, default ""
    meas_file : str
        output measurement file name, default "measurements.txt"
    spec_file : str
        output specimen file name, default "specimens.txt"
    samp_file: str
        output sample file name, default "samples.txt"
    site_file : str
        output site file name, default "sites.txt"
    loc_file : str
        output location file name, default "locations.txt"
    specnum : int
        number of characters to designate a specimen, default 0
    samp_con : str
        sample/site naming convention, default '1', see info below
    location : str
        location name, default "unknown"
    lat : float or str
        latitude, used for sites whose file gives none, default ""
    lon : float or str
        longitude, used for sites whose file gives none, default ""
    noave : bool
        do not average repeated measurements of a step, default True: unlike in
        the other converters, every row of a file is kept, because the limits
        of the stored fits refer to them
    meth_code : str
        colon-delimited sample orientation method codes, default "" (written as SO-NO)
        e.g. SO-MAG, SO-SUN, SO-POM, SO-CMD-NORTH
    instrument : str
        instrument code for the measurements, default ""
    user : str
        analyst, default ""
    interpretations : bool
        write the fits stored in the files to the specimens table, default True
    tolerance : float
        largest angle in degrees allowed between the geographic (or
        tilt-corrected) directions stored in a file and those calculated from
        the converted orientation (or bedding), default 0.5
    m_rows : str
        type of the steps in rows with ID M when the heading of the step
        column gives no unit (Step[ ]): 'T' for thermal steps in degrees C,
        'A' for alternating field steps in mT; default "", with which such
        files are not converted (see Measurements below)
    step_type : str
        type of every demagnetization step (rows with ID A, T or M), whatever the
        file says: 'T' for thermal steps in degrees C, 'A' for alternating field
        steps in mT; default "", the type of each row as in the file. Some
        laboratories write thermal steps as alternating field steps (ID A, mT)
        in tens of degrees C; such files are read with step_type='T' and
        step_scale=10.
    step_scale : float
        factor by which the step values and the fit limits written in the file
        are multiplied before they are converted, default 1. When step_type or
        step_scale is set, a first step of the file that is thermal (after
        step_type) and at 30 degrees C or less (after scaling) is the NRM; a
        first step above 30 degrees C stays a thermal step.
    af_offset : float
        for files whose alternating field steps are written as thermal steps
        (ID T, Step[°C]) of af_offset plus the field in mT, as in some
        laboratory exports (a step of 165 for 65 mT with af_offset=100): every
        row with ID T, and every fit limit in degrees C, is read as an
        alternating field step of the value less af_offset, in mT; a step or
        limit below af_offset stops the conversion. Default 0, with which T rows
        are thermal steps. Use it only on files written this way; it cannot be
        combined with step_type or step_scale.
    specname : bool
        if True, name each specimen after its file name without the extension;
        if False (default), use the name in the file (see Files below)

    Returns
    ---------
    Tuple : (True or False indicating if conversion was successful, file name written)

    Info
    --------
    Files:
        A file without measurements is skipped. When two files hold the same
        specimen with identical headers and measurements, the one with more
        stored fits is used; if they differ, the conversion stops.
        The specimen name is the Name field of the file, unless specname is
        True. Remasoft keeps the first 8 characters of a name it read from a
        2G file, so specimens whose names differ only after the 8th character
        (GTX080101A and GTX080102A) can share a name in their .rs3 files; a
        warning suggests specname=True when the name in a file is a shorter
        start of its file name (leaving out a copy suffix such as ' (2)').
        With specname=True, copies of a file under
        another name are different specimens.

    Orientation:
        The header gives the sample orientation (SDec, SInc), the bedding
        (BDec, BInc) and the AGICO orientation parameters, defined in the
        Remasoft manual as clock positions on the frontal (top) side of the core:
            P1  clock value (12, 3, 6, 9) of the fiducial mark, which is the X axis
                of the specimen
            P2  0 if SInc is the dip of the frontal side, 90 if it is the plunge
                of the core axis
            P3  clock value of the direction whose azimuth, SDec, was measured
            P4  0 if BDec is the dip direction of the bedding, 90 if it is the
                strike (right-hand rule)
        They are converted to the MagIC convention (azimuth and dip of the
        specimen X axis; bedding dip direction and dip). For the 12 o'clock line,
            azimuth = SDec - 30 * P3
            dip = SInc - 90 if P2 is 90; dip = -SInc if P2 is 0
        With P1 = 12 this is the X axis. With P1 = 6 the X axis is the opposite
        line (azimuth + 180, dip of opposite sign). With P1 = 3 or 9 the X axis
        is horizontal and the specimen Y axis is not, which azimuth and dip
        cannot describe; the declinations in specimen coordinates are then
        rotated by 30 * P1 so that they refer to the 12 o'clock line, and the
        descriptions of the measurements and of the fits in specimen
        coordinates say so.
        The directions rotated with the converted values are compared with the
        geographic and tilt-corrected directions stored in the file, and the
        conversion stops if they differ by more than tolerance. The settings
        P1-P3 = 12 90 12, 12 0 12 and 6 0 6 have been checked against files in
        this way. Other settings and the bedding conversion have not been run
        on real files and rely on this comparison.

    Measurements:
        Rows with ID N are the NRM, T thermal steps in degrees C and A
        alternating field steps in mT. Remasoft writes ID M when the type of
        step was not set (e.g. for steps labelled with numbers only), and then
        usually leaves the heading of the step column blank (Step[ ]). M rows
        are thermal steps if the heading reads Step[°C], alternating field
        steps if it reads Step[mT], and otherwise of the type given by m_rows;
        without it, the conversion stops. The description of each such
        measurement says how its type was set. The moment is volume
        normalized (A/m) and the directions written are in specimen
        coordinates. Each row keeps its own treatment: an A row at 0 mT after
        a heating is LT-AF-Z, not LT-NO. The experiment of a specimen is
        LP-DIR-T, LP-DIR-AF, or LP-DIR-T:LP-DIR-AF when it has both kinds of
        steps, and is written to every measurement and to the specimens table
        (experiments and, for a specimen without stored fits, method_codes).

    Interpretations:
        Each stored fit is written to the specimens table in specimen,
        geographic and (with bedding) tilt-corrected coordinates:
            C row              DE-BFL    (MAD in dir_mad_free)
            C row flagged OA   DE-BFL-A  (anchored to the origin; MAD in dir_mad_anc)
            C row flagged O    DE-BFL-O  (origin included as a point), or DE-BFL-A (see below)
            C row flagged A    DE-BFL    (anchored to the last step; said in the description)
            G row              DE-BFP    (direction is the pole of the plane)
        A G row with every direction 0.0 (a great circle saved without a
        pole) is left out, with a warning.
        Remasoft offers "Include ORIGIN" and "Anchor to last point" for a line,
        and both together anchor it to the origin. Each line flagged OA, O or
        not flagged is recalculated in specimen coordinates from the steps
        between its limits, as a free line, a line anchored to the origin and
        a free line with the origin as a point. The flag O alone has been
        found both for free lines with the origin added and for lines
        anchored to the origin. When the calculation the flag names does not
        give the stored direction and MAD and exactly one other does, the
        line is written as that one (e.g. a line flagged O that is the
        anchored one as DE-BFL-A, MAD in dir_mad_anc), with a warning and a
        description. When none does (e.g. if the fit starts before its first
        limit, skips steps, or the steps were changed after the fit), or two
        others do, the codes of the flag are kept and the description and a
        warning say so. When the flagged calculation and another both give
        the stored line, the flag decides. The flag A alone has not been
        seen in a file.
        The great-circle window can also save the Fisher mean of the
        selected steps; how the file marks that is not known, and every G
        row is written as a plane.
        The file records only the first and last step of a fit, as labels.
        A limit written as a number alone (250) is in the unit of the steps
        of the file (degrees C for T rows, mT for A rows).
        dir_n_measurements is the number of steps between them, which is wrong
        if steps inside the range were left out of the fit. A note saved with a
        fit is written to the description.
        The susceptibility column (K) is not converted.

    Sample naming convention:
        [1] XXXXY: where XXXX is an arbitrary length site designation and Y
            is the single character sample designation.  e.g., TG001a is the
            first sample from site TG001.    [default]
        [2] XXXX-YY: YY sample from site XXXX (XXX, YY of arbitrary length)
        [3] XXXX.YY: YY sample from site XXXX (XXX, YY of arbitrary length)
        [4-Z] XXXX[YYY]:  YYY is sample designation with Z characters from site XXX
        [5] site name = sample name
        [7-Z] [XXX]YYY:  XXX is site designation with Z characters from samples  XXXYYY
        A site name in the Site field of a file takes precedence. Latitude
        and longitude in a file that are not decimal degrees (41.12.044) are
        written to the description of the site instead, with a warning.
    """
    input_dir_path, output_dir_path = pmag.fix_directories(input_dir_path, dir_path)
    specnum = - int(specnum)
    samp_con = str(samp_con)
    version_num = pmag.get_version()
    m_rows = str(m_rows).strip().upper()
    if m_rows not in ('', 'T', 'A'):
        message = "m_rows must be 'T' (thermal steps in degrees C) or 'A' (alternating field steps in mT)"
        print(message)
        return False, message
    step_type = str(step_type).strip().upper()
    if step_type not in ('', 'T', 'A'):
        message = "step_type must be 'T' (thermal steps in degrees C) or 'A' (alternating field steps in mT)"
        print(message)
        return False, message
    try:
        step_scale = float(step_scale)
        if step_scale <= 0:
            raise ValueError
    except (TypeError, ValueError):
        message = "step_scale must be a positive number"
        print(message)
        return False, message
    try:
        af_offset = float(af_offset or 0)
    except (TypeError, ValueError):
        message = "af_offset must be a number"
        print(message)
        return False, message
    if af_offset and (step_type or step_scale != 1):
        message = "af_offset cannot be combined with step_type or step_scale"
        print(message)
        return False, message

    samp_con, Z, message = pmag.parse_samp_con(samp_con)
    if message:
        print(message)
        return False, message

    # input files
    if isinstance(mag_file, (list, tuple)):
        mag_files = [pmag.resolve_file_name(f, input_dir_path) for f in mag_file]
    elif mag_file:
        mag_files = [pmag.resolve_file_name(mag_file, input_dir_path)]
    elif os.path.isdir(input_dir_path):
        mag_files = sorted(os.path.join(input_dir_path, f) for f in os.listdir(input_dir_path)
                           if f.lower().endswith('.rs3'))
    else:
        mag_files = []
    if not mag_files:
        print('no .rs3 files found in', input_dir_path)
        return False, 'no .rs3 files found'

    # output files
    meas_file = pmag.resolve_file_name(meas_file, output_dir_path)
    spec_file = pmag.resolve_file_name(spec_file, output_dir_path)
    samp_file = pmag.resolve_file_name(samp_file, output_dir_path)
    site_file = pmag.resolve_file_name(site_file, output_dir_path)
    loc_file = pmag.resolve_file_name(loc_file, output_dir_path)

    SpecRecs, SampRecs, SiteRecs, MeasRecs = [], [], [], []
    orientations, site_names = {}, []
    # read the files; copies of a specimen (same header and measurements) are used once
    contents = {}
    for rs3_file in mag_files:
        try:
            head, steps, fits = _rs3_read_file(rs3_file)
        except (IOError, ValueError) as ex:
            print(ex)
            return False, str(ex)
        file_name = os.path.split(rs3_file)[1]
        stem = os.path.splitext(file_name)[0]
        if not steps:
            print('-W- {} has no measurements, skipped'.format(file_name))
            continue
        if head.get('shifted header'):
            print('-W- {}: the orientation fields of the header are written off their columns; '
                  'read in order as SDec {} SInc {} BDec {} BInc {} P1-P4 {} {} {} {}'.format(
                      file_name, *(head[k] for k in ('SDec', 'SInc', 'BDec', 'BInc', 'P1', 'P2', 'P3', 'P4'))))
        # specimen name: the name in the file, or the file name
        specimen = head['Name']
        shortened = False
        if specname:
            specimen = stem
        elif not specimen:
            print('-W- {} gives no specimen name; the file name is used'.format(file_name))
            specimen = stem
        else:
            # Remasoft keeps 8 characters of a name read from a 2G file; a
            # copy suffix such as ' (2)' in the file name is not part of the name
            copy_stem = re.sub(r'\s*\(\d+\)$', '', stem)
            shortened = len(copy_stem) > len(specimen) and copy_stem.upper().startswith(specimen.upper())
        if shortened:
            print('-W- {}: the specimen name in the file, {}, is the start of the file name; '
                  'use specname=True to name the specimen after the file'.format(file_name, specimen))
        if specimen in contents:
            other_name, other_head, other_steps, other_fits = contents[specimen]
            if head != other_head or steps != other_steps:
                message = '{} and {} both hold specimen {}, with different headers or measurements'.format(
                    other_name, file_name, specimen)
                if shortened:
                    message += '; use specname=True to name the specimens after their files'
                print(message)
                return False, message
            print('-W- {} and {} hold the same measurements of specimen {}; the file with more '
                  'stored fits is used'.format(other_name, file_name, specimen))
            if len(fits) <= len(other_fits):
                continue
        contents[specimen] = (file_name, head, steps, fits)

    for specimen, (file_name, head, steps, fits) in contents.items():
        if specnum != 0:
            sample = specimen[:specnum]
        else:
            sample = specimen
        # Remasoft can save a great circle with every direction 0.0, that is
        # without a pole; it is left out (before any rotation for P1 = 3 or 9)
        poleless = [fit['ID'] == 'G' and all(not fit[key] for key in
                                             ('Dsp', 'Isp', 'Dge', 'Ige', 'Dtc', 'Itc', 'Dfc', 'Ifc'))
                    for fit in fits]
        if any(poleless):
            print('-W- {}: great circle {} is stored without a pole (every direction 0.0) and is '
                  'left out'.format(file_name, ', '.join(fit['name'] for fit, no_pole in zip(fits, poleless)
                                                          if no_pole)))
            fits = [fit for fit, no_pole in zip(fits, poleless) if not no_pole]
        if head.get('Site'):
            site = head['Site']
        else:
            site = pmag.parse_site(sample, samp_con, Z)

        # rows with ID M: the type of step from the unit of the step column, or from m_rows
        if any(step['ID'] == 'M' for step in steps):
            unit = head.get('Step unit', '')
            m_type = {'\xb0C': 'T', 'C': 'T', 'mT': 'A'}.get(unit, '')
            if m_type:
                m_note = 'Remasoft ID M; {} step from the unit of the step column (Step[{}])'.format(
                    {'T': 'thermal', 'A': 'alternating field'}[m_type], unit)
            elif m_rows:
                m_type = m_rows
                m_note = 'Remasoft ID M; {} step as set by m_rows'.format(
                    {'T': 'thermal', 'A': 'alternating field'}[m_type])
            else:
                message = ("{}: the heading of the step column (Step[{}]) does not give the type of "
                           "the steps with ID M; set m_rows to 'T' (degrees C) or 'A' (mT)").format(
                               file_name, unit)
                print(message)
                return False, message
            print('-W- {}: {} rows with ID M read as {} steps'.format(
                file_name, sum(step['ID'] == 'M' for step in steps),
                {'T': 'thermal (degrees C)', 'A': 'alternating field (mT)'}[m_type]))
            for step in steps:
                if step['ID'] == 'M':
                    step['ID'] = m_type
                    step['note'] = m_note
        # alternating field steps written as thermal steps of af_offset + the field in mT
        if af_offset:
            for step in steps:
                if step['ID'] != 'T':
                    continue
                value = float(step['Step'])
                if value < af_offset:
                    message = ('{}: step {} is below af_offset ({:g}), so it is not an alternating field step '
                               'written with that offset').format(file_name, step['Step'], af_offset)
                    print(message)
                    return False, message
                step['ID'] = 'A'
                step['note'] = 'written in the file as a thermal step of {}; an alternating field of {:g} mT'.format(
                    step['Step'], value - af_offset)
                step['Step'] = '{:g}'.format(value - af_offset)
            for fit in fits:
                for key in ('Limit1', 'Limit2'):
                    label = fit[key]
                    if label.endswith('C'):
                        value = float(label[:-1].rstrip('\xb0\xba '))
                        if value < af_offset:
                            message = '{}: fit limit {} is below af_offset ({:g})'.format(file_name, label, af_offset)
                            print(message)
                            return False, message
                        fit[key] = '{:g}mT'.format(value - af_offset)
            if head.get('Step unit', '') in ('\xb0C', 'C'):
                head['Step unit'] = 'mT'
        # the type and scale of the steps set by step_type and step_scale
        nrm_value = None
        if step_type or step_scale != 1:
            names = {'T': 'thermal', 'A': 'alternating field'}
            units = {'T': 'degrees C', 'A': 'mT'}
            for k, step in enumerate(steps):
                if step['ID'] not in ('A', 'T', 'M'):
                    continue
                written = 'step {} with ID {}'.format(step['Step'], step['ID'])
                new_type = step_type or step['ID']
                value = _scaled_step(step['Step'], step_scale)
                step['Step'] = '{:g}'.format(value)
                if new_type == 'T' and k == 0 and value <= ROOM_TEMPERATURE_LIMIT:
                    step['ID'] = 'N'
                    nrm_value = value
                    step['note'] = ('written as {} in the file; read as the NRM, at {:g} degrees C '
                                    '(step_type={!r}, step_scale={:g})').format(written, value, step_type, step_scale)
                    continue
                step['ID'] = new_type
                step['note'] = ('written as {} in the file; read as {} {} step of {:g} {} '
                                '(step_type={!r}, step_scale={:g})').format(
                                    written, 'an' if new_type == 'A' else 'a', names[new_type], value,
                                    units.get(new_type, ''), step_type, step_scale)
            print('-W- {}: steps read as {}, values multiplied by {:g}'.format(
                file_name, names.get(step_type, 'written') if step_type else 'written', step_scale))
            for fit in fits:
                for key in ('Limit1', 'Limit2'):
                    label = fit[key]
                    if label == 'NRM':
                        continue
                    number = re.match(r'(\d+\.?\d*|\.\d+)\s*(mT|\xb0C|\xbaC|C)?$', label)
                    if not number:
                        continue
                    unit = step_type or {'mT': 'A', None: ''}.get(number.group(2), 'T')
                    value = _scaled_step(number.group(1), step_scale)
                    if nrm_value is not None and value == nrm_value:
                        fit[key] = 'NRM'
                    elif unit:
                        fit[key] = '{:g}{}'.format(value, {'A': 'mT', 'T': '\xb0C'}[unit])
                    else:
                        fit[key] = '{:g}'.format(value)
        # fit limits written as numbers alone are in the unit of the steps
        step_types = set(step['ID'] for step in steps) - set(['N'])
        if len(step_types) == 1:
            bare_unit = {'T': 'C', 'A': 'mT'}.get(step_types.pop(), '')
        else:
            bare_unit = {'\xb0C': 'C', 'C': 'C', 'mT': 'mT'}.get(head.get('Step unit', ''), '')

        # sample orientation and bedding, checked against the directions in the file
        azimuth, dip, bed_dip_direction, bed_dip = "", "", "", ""
        rotation_note = ""
        if head.get('SDec') and head.get('SInc'):
            try:
                P1, P2, P3 = int(head['P1']), int(head['P2']), int(head['P3'])
            except (KeyError, ValueError):
                message = '{}: orientation parameters P1-P3 are missing'.format(file_name)
                print(message)
                return False, message
            if P1 not in (12, 3, 6, 9) or P3 not in (12, 3, 6, 9) or P2 not in (0, 90):
                message = '{}: orientation parameters P1-P3 = {} {} {} are not supported'.format(
                    file_name, P1, P2, P3)
                print(message)
                return False, message
            # the 12 o'clock line of the frontal side of the core
            azimuth, dip = _agico_orientation(float(head['SDec']), float(head['SInc']), P2, P3)
            # the specimen X axis (fiducial mark) is at P1 o'clock
            if P1 == 6:
                azimuth, dip = (azimuth + 180.) % 360., -dip
            elif P1 in (3, 9):
                dec_rotation = 30. * P1
                rotation_note = ('declination in specimen coordinates rotated by {:.0f} degrees from the '
                                 'fiducial mark to the 12 o\'clock line of the core (Remasoft P1 = {})').format(
                                     dec_rotation, P1)
                print('-W- {}: {}'.format(file_name, rotation_note))
                for row in steps + fits:
                    if row['Dsp'] is not None:
                        row['Dsp'] = (row['Dsp'] + dec_rotation) % 360.
            oriented = [s for s in steps if s['Dge'] is not None and s['Dsp'] is not None]
            if oriented:
                calculated = [pmag.dogeo(s['Dsp'], s['Isp'], azimuth, dip) for s in oriented]
                stored = [[s['Dge'], s['Ige']] for s in oriented]
                misfit = np.max(pmag.angle(np.array(calculated), np.array(stored)))
                if misfit > tolerance:
                    message = ('{}: geographic directions calculated from the sample orientation differ '
                               'from those in the file by up to {:.1f} degrees (P1-P4 = {} {} {} {})').format(
                                   file_name, misfit, head['P1'], head['P2'], head['P3'], head.get('P4', ''))
                    print(message)
                    return False, message
        if head.get('BDec') and head.get('BInc'):
            try:
                P4 = int(head['P4'])
            except (KeyError, ValueError):
                P4 = None
            if P4 == 0:
                bed_dip_direction = float(head['BDec']) % 360.
            elif P4 == 90:
                bed_dip_direction = (float(head['BDec']) + 90.) % 360.
            else:
                message = '{}: orientation parameter P4 = {} is not supported'.format(
                    file_name, head.get('P4', ''))
                print(message)
                return False, message
            bed_dip = float(head['BInc'])
            tilted = [s for s in steps if s['Dtc'] is not None and s['Dge'] is not None]
            if tilted:
                calculated = [pmag.dotilt(s['Dge'], s['Ige'], bed_dip_direction, bed_dip) for s in tilted]
                stored = [[s['Dtc'], s['Itc']] for s in tilted]
                misfit = np.max(pmag.angle(np.array(calculated), np.array(stored)))
                if misfit > tolerance:
                    message = ('{}: tilt-corrected directions calculated from the bedding differ from '
                               'those in the file by up to {:.1f} degrees (P4 = {})').format(
                                   file_name, misfit, head['P4'])
                    print(message)
                    return False, message
            else:
                print('-W- {} gives bedding but no tilt-corrected directions to check it against'.format(
                    file_name))

        # samples and sites
        if sample not in orientations:
            orientations[sample] = (azimuth, dip, bed_dip_direction, bed_dip)
            SampRec = {'sample': sample, 'site': site, 'citations': 'This study'}
            if azimuth != "":
                SampRec['azimuth'] = '%7.1f' % (azimuth)
                SampRec['dip'] = '%7.1f' % (dip)
            if bed_dip_direction != "":
                SampRec['bed_dip_direction'] = '%7.1f' % (bed_dip_direction)
                SampRec['bed_dip'] = '%7.1f' % (bed_dip)
            SampRec['method_codes'] = meth_code if meth_code else 'SO-NO'
            if user:
                SampRec['analysts'] = user
            SampRecs.append(SampRec)
        elif orientations[sample] != (azimuth, dip, bed_dip_direction, bed_dip):
            print('-W- specimen {} has a different orientation or bedding from an earlier specimen of '
                  'sample {}; the sample keeps the first'.format(specimen, sample))
        if site not in site_names:
            site_names.append(site)
            SiteRec = {'site': site, 'location': location, 'citations': 'This study'}
            SiteRec['lat'] = head.get('Latitude') or lat
            SiteRec['lon'] = head.get('Longitude') or lon
            if head.get('Height'):
                SiteRec['height'] = head['Height']
            notes = ['{}: {}'.format(key, head[key]) for key in ('Rock', 'Age', 'Fm', 'Note') if head.get(key)]
            # coordinates that are not decimal degrees (41.12.044) go to the description
            for key, column in (('Latitude', 'lat'), ('Longitude', 'lon')):
                try:
                    if str(SiteRec[column]).strip():
                        float(SiteRec[column])
                except ValueError:
                    print('-W- {}: {} {} is not in decimal degrees and is written to the description '
                          'of site {}'.format(file_name, key, SiteRec[column], site))
                    notes.append('{} in the file: {}'.format(key, SiteRec[column]))
                    SiteRec[column] = ''
            if notes:
                SiteRec['description'] = '; '.join(notes)
            SiteRecs.append(SiteRec)

        if any(step['K'] for step in steps):
            print('-W- {}: the susceptibility column (K) is not converted'.format(file_name))

        # measurements: each row keeps the treatment of its own label (an A row at
        # 0 mT after a heating is an AF step, not an NRM), so the method codes are
        # set here rather than worked out again by pmag.measurements_methods3
        rows = []
        for k, step in enumerate(steps):
            try:
                treat = float(step['Step'])
                float(step['M'])
                if step['Dsp'] is None or step['Isp'] is None:
                    raise ValueError
            except ValueError:
                message = '{}: step {} {} could not be read'.format(file_name, step['Step'], step['M'])
                print(message)
                return False, message
            MeasRec = {}
            MeasRec["specimen"] = specimen
            MeasRec["citations"] = "This study"
            MeasRec['software_packages'] = version_num
            MeasRec["treat_temp"] = '%8.3e' % (273)  # room temp in kelvin
            MeasRec["meas_temp"] = '%8.3e' % (273)  # room temp in kelvin
            MeasRec["treat_ac_field"] = '0'
            MeasRec["quality"] = 'g'
            MeasRec["standard"] = 'u'
            if step['ID'] == 'N' or (k == 0 and treat == 0):
                meas_type = "LT-NO"
            elif step['ID'] == 'T':
                meas_type = "LT-T-Z"
                MeasRec["treat_temp"] = '%8.3e' % (treat + 273.)  # temp in kelvin
            elif step['ID'] == 'A':
                meas_type = "LT-AF-Z"
                MeasRec["treat_ac_field"] = '%8.3e' % (treat * 1e-3)  # convert from mT to tesla
            else:
                message = '{}: measurement type {} unknown'.format(file_name, step['ID'])
                print(message)
                return False, message
            MeasRec["magn_volume"] = step['M']  # A/m
            MeasRec["dir_dec"] = '%7.1f' % (step['Dsp'])
            MeasRec["dir_inc"] = '%7.1f' % (step['Isp'])
            MeasRec['method_codes'] = meas_type
            notes = [note for note in (step.get('note', ''), rotation_note) if note]
            if notes:
                MeasRec['description'] = '; '.join(notes)
            if instrument:
                MeasRec['instrument_codes'] = instrument
            if user:
                MeasRec['analysts'] = user
            rows.append(MeasRec)
        if not noave:
            rows = _rs3_average_repeats(rows)
        # the experiment: thermal, alternating field, or both (e.g. one heating
        # followed by AF steps)
        types = [row['method_codes'] for row in rows]
        protocols = [code for meas_type, code in (('LT-T-Z', 'LP-DIR-T'), ('LT-AF-Z', 'LP-DIR-AF'))
                     if meas_type in types] or ['LP-NO']  # LP-NO: the NRM only
        experiment = specimen + '_' + '_'.join(protocols)
        for k, MeasRec in enumerate(rows):
            MeasRec['method_codes'] = ':'.join([MeasRec['method_codes']] + protocols + (
                ['DE-VM'] if MeasRec.pop('averaged', False) else []))
            MeasRec['experiment'] = experiment
            MeasRec['measurement'] = '{}-{}'.format(experiment, k + 1)
            MeasRec['treat_step_num'] = str(k + 1)
            MeasRec['sequence'] = str(len(MeasRecs) + 1)
            MeasRecs.append(MeasRec)

        # specimens: one record, or one per stored fit and coordinate system
        if not (interpretations and fits):
            SpecRec = {'specimen': specimen, 'sample': sample, 'citations': 'This study',
                       'experiments': experiment, 'method_codes': ':'.join(protocols)}
            if user:
                SpecRec['analysts'] = user
            SpecRecs.append(SpecRec)
            continue
        # the AF steps (in mT) and thermal steps (in °C) of the specimen, to check the type of each fit limit
        step_values = {unit: {float(step['Step']) for step in steps if step['ID'] == ID}
                       for unit, ID in (('T', 'A'), ('K', 'T'))}
        # a limit 'NRM' is the first step, if that step is the NRM: written N, or as an AF step at
        # 0 mT or a thermal step at room temperature; a file can also start at a demagnetization step
        # (amf0403, NE Svalbard, starts at 20 mT), and then the steps of the fit are not known
        nrm_in_file = bool(steps) and (steps[0]['ID'] not in ('A', 'T') or
                                       float(steps[0]['Step']) <= {'A': 0., 'T': 25.}[steps[0]['ID']])
        recoded, not_reproduced, without_nrm = [], [], []
        for fit in fits:
            FitRec = {'specimen': specimen, 'sample': sample, 'citations': 'This study',
                      'experiments': experiment,
                      'dir_comp': fit['name'], 'result_quality': 'g', 'software_packages': 'Remasoft'}
            if user:
                FitRec['analysts'] = user
            descriptions = []
            if fit['ID'] == 'G':
                fit_code = 'DE-BFP'
                FitRec['dir_mad_free'] = fit['Prec']
            elif fit['flag'] == 'OA':
                fit_code = 'DE-BFL-A'
                FitRec['dir_mad_anc'] = fit['Prec']
            elif fit['flag'] == 'O':
                fit_code = 'DE-BFL-O'
                FitRec['dir_mad_free'] = fit['Prec']
            else:
                fit_code = 'DE-BFL'
                FitRec['dir_mad_free'] = fit['Prec']
                if fit['flag'] == 'A':
                    descriptions.append('line anchored to the last step of the fit')
            if fit['flag'] and (fit['ID'] == 'G' or fit['flag'] not in ('OA', 'O', 'A')):
                descriptions.append('Remasoft flag: {}'.format(fit['flag']))
            if fit['note']:
                descriptions.append(fit['note'])
            # limits of the fit, in tesla or kelvin
            try:
                number1, value1, unit1 = _rs3_limit(fit['Limit1'], bare_unit)
                number2, value2, unit2 = _rs3_limit(fit['Limit2'], bare_unit)
            except ValueError as ex:
                message = '{}: {}'.format(file_name, ex)
                if not bare_unit and any(re.match(r'(\d+\.?\d*|\.\d+)$', fit[key]) for key in ('Limit1', 'Limit2')):
                    message += '; a limit without a unit takes the unit of the steps, which is not clear in this file'
                print(message)
                return False, message
            # Remasoft can write the limit of a fit at an AF step with the degree sign
            value1, unit1, retyped1 = _rs3_limit_type(number1, value1, unit1, step_values)
            value2, unit2, retyped2 = _rs3_limit_type(number2, value2, unit2, step_values)
            retyped = [(fit[key], number, limit_unit) for key, number, limit_unit, is_retyped in
                       (('Limit1', number1, unit1, retyped1), ('Limit2', number2, unit2, retyped2)) if is_retyped]
            if retyped:
                descriptions.append('{} written as {} in the file {} {}'.format(
                    'limits' if len(retyped) == 2 else 'limit',
                    ' and '.join(label for label, number, limit_unit in retyped),
                    'are' if len(retyped) == 2 else 'is',
                    ' and '.join(_rs3_limit_label(number, limit_unit) for label, number, limit_unit in retyped)))
            unit = unit2 or unit1
            lab_code = {'T': 'LP-DIR-AF', 'K': 'LP-DIR-T', '': ''}[unit]
            if unit1 and unit2 and unit1 != unit2:
                descriptions.append('fit from {} to {}'.format(_rs3_limit_label(number1, unit1),
                                                              _rs3_limit_label(number2, unit2)))
                lab_code = 'LP-DIR-T:LP-DIR-AF'
            elif unit:
                room = 0. if unit == 'T' else 273.
                FitRec['meas_step_min'] = '%8.3e' % (room if value1 is None else value1)
                FitRec['meas_step_max'] = '%8.3e' % (room if value2 is None else value2)
                FitRec['meas_step_unit'] = unit
            # number of steps from the first limit to the last
            if 'NRM' in (fit['Limit1'], fit['Limit2']) and not nrm_in_file:
                descriptions.append('the fit starts at the NRM, which is not among the steps in the file')
                without_nrm.append(fit['name'])
            first, last = None, None
            for k, step in enumerate(steps):
                is_first = (fit['Limit1'] == 'NRM' and k == 0 and nrm_in_file) or (
                    unit1 and step['ID'] == {'T': 'A', 'K': 'T'}[unit1] and float(step['Step']) == number1)
                is_last = (fit['Limit2'] == 'NRM' and k == 0 and nrm_in_file) or (
                    unit2 and step['ID'] == {'T': 'A', 'K': 'T'}[unit2] and float(step['Step']) == number2)
                if is_first and first is None:
                    first = k
                if is_last:
                    last = k
            if first is not None and last is not None and last >= first:
                n_steps = last - first + 1
                if not noave:
                    # repeated rows of a step are one averaged measurement
                    n_steps -= sum(1 for k in range(first + 1, last + 1)
                                   if (steps[k]['ID'], steps[k]['Step']) == (steps[k - 1]['ID'], steps[k - 1]['Step']))
                FitRec['dir_n_measurements'] = str(n_steps)
                # check the line type against the measurements: the flag O alone has been
                # found both for free lines with the origin added and for lines anchored to it
                expected = {'': 'free', 'OA': 'anchored', 'O': 'origin'}.get(fit['flag'])
                if fit['ID'] == 'C' and expected and last > first:
                    results, matches = _rs3_line_calculations(steps[first:last + 1], fit)
                    flag_text = 'flag {}'.format(fit['flag']) if fit['flag'] else 'no flag'
                    if expected in matches:
                        # the calculation the flag names; if another one also gives the stored
                        # line within the tolerances, the flag decides
                        pass
                    elif len(matches) == 1:
                        # one other calculation gives the stored direction and MAD: that one is written
                        found = matches[0]
                        fit_code = _RS3_LINE_CODES[found]
                        mad = FitRec.pop('dir_mad_anc' if 'dir_mad_anc' in FitRec else 'dir_mad_free')
                        FitRec['dir_mad_anc' if found == 'anchored' else 'dir_mad_free'] = mad
                        descriptions.append('Remasoft {}, but the stored line is the {} (recalculated from the '
                                            'steps between its limits)'.format(flag_text, _RS3_LINE_NAMES[found]))
                        recoded.append((fit['name'], flag_text, found))
                    else:
                        if matches:
                            text = 'given by both the {} and the {}'.format(
                                *[_RS3_LINE_NAMES[m] for m in matches[:2]])
                        else:
                            closest = min(results, key=lambda m: results[m][0])
                            text = ('not reproduced from the steps between its limits by a free, an anchored or '
                                    'an origin-included line (closest: the {}, {:.1f} degrees from the stored '
                                    'direction, MAD {:.1f} against {:.1f})').format(
                                        _RS3_LINE_NAMES[closest], results[closest][0], results[closest][1],
                                        fit['Prec'])
                        descriptions.append('the stored line ({}) is {}'.format(flag_text, text))
                        not_reproduced.append(fit['name'])
            else:
                print('-W- {}: the limits of fit {} ({} to {}) were not found among the steps'.format(
                    file_name, fit['name'], fit['Limit1'], fit['Limit2']))
            # one record per coordinate system
            coordinates = [(-1, 'Dsp', 'Isp', 'DA-DIR')]
            if azimuth != "":
                coordinates.append((0, 'Dge', 'Ige', 'DA-DIR-GEO'))
            if bed_dip_direction != "":
                coordinates.append((100, 'Dtc', 'Itc', 'DA-DIR-TILT'))
            for tilt_correction, dec_key, inc_key, coordinate_code in coordinates:
                if fit[dec_key] is None or fit[inc_key] is None:
                    continue
                SpecRec = dict(FitRec)
                notes = descriptions + ([rotation_note] if rotation_note and tilt_correction == -1 else [])
                if notes:
                    SpecRec['description'] = '; '.join(notes)
                SpecRec['dir_dec'] = '%7.1f' % (fit[dec_key])
                SpecRec['dir_inc'] = '%7.1f' % (fit[inc_key])
                SpecRec['dir_tilt_correction'] = str(tilt_correction)
                SpecRec['method_codes'] = ':'.join(
                    code for code in (fit_code, lab_code, coordinate_code) if code)
                SpecRecs.append(SpecRec)
        for name, flag_text, found in recoded:
            if flag_text == 'flag O' and found == 'anchored':
                print('-W- {}: fit {} is flagged O (origin included) but is the line anchored to the origin; '
                      'written as DE-BFL-A'.format(file_name, name))
            else:
                print('-W- {}: fit {} has {} but is the {}; written as {}'.format(
                    file_name, name, flag_text, _RS3_LINE_NAMES[found], _RS3_LINE_CODES[found]))
        if without_nrm:
            print('-W- {}: {} {} at the NRM, which is not in the file; the number of steps is not written'.format(
                file_name, ('fit ' if len(without_nrm) == 1 else 'fits ') + ', '.join(without_nrm),
                'starts' if len(without_nrm) == 1 else 'start'))
        if not_reproduced:
            print('-W- {}: {} {} not reproduced by the calculation its flag names (see the description)'.format(
                file_name, ('fit ' if len(not_reproduced) == 1 else 'fits ') + ', '.join(not_reproduced),
                'is' if len(not_reproduced) == 1 else 'are'))

    if not MeasRecs:
        print('no measurements found in the .rs3 files')
        return False, 'no measurements found in the .rs3 files'

    LocRec = {'location': location, 'citations': 'This study'}
    site_lats = [float(rec['lat']) for rec in SiteRecs if str(rec['lat']).strip() != ""]
    site_lons = [float(rec['lon']) for rec in SiteRecs if str(rec['lon']).strip() != ""]
    if site_lats and site_lons:
        LocRec['lat_n'], LocRec['lat_s'] = max(site_lats), min(site_lats)
        LocRec['lon_e'], LocRec['lon_w'] = max(site_lons), min(site_lons)
    LocRecs = [LocRec]

    con = cb.Contribution(output_dir_path, read_tables=[])

    con.add_magic_table_from_data(dtype='specimens', data=SpecRecs)
    con.add_magic_table_from_data(dtype='samples', data=SampRecs)
    con.add_magic_table_from_data(dtype='sites', data=SiteRecs)
    con.add_magic_table_from_data(dtype='locations', data=LocRecs)
    con.add_magic_table_from_data(dtype='measurements', data=MeasRecs)

    con.tables['specimens'].write_magic_file(custom_name=spec_file, dir_path=dir_path)
    con.tables['samples'].write_magic_file(custom_name=samp_file, dir_path=dir_path)
    con.tables['sites'].write_magic_file(custom_name=site_file, dir_path=dir_path)
    con.tables['locations'].write_magic_file(custom_name=loc_file, dir_path=dir_path)
    con.tables['measurements'].write_magic_file(custom_name=meas_file, dir_path=dir_path)

    return True, meas_file


### SIO_magic conversion

def _sio_step_units(lines):
    """
    The unit of the step of each data line of an SIO file, as its comment field
    (mm/dd/yy;hh:mm;C or mT;...: the newest format) gives it: 'T' for C, 'AF'
    for mT, None for a line that does not give it.
    """
    units = []
    for line in lines:
        rec = line.split()
        if len(line) <= 2 or len(rec) < 2:
            continue
        code = rec[6].split(';') if len(rec) > 6 else []
        if len(code) > 2 and code[2][-1:].upper() == 'C':
            units.append('T')
        elif len(code) > 2 and code[2] == 'mT':
            units.append('AF')
        else:
            units.append(None)
    return units


def _sio_protocol_problem(lines, codes, labfield, peakfield, arm_labfield, trm_peakT):
    """
    Why an SIO file cannot be converted with these lab protocols, or ''.

    Without a protocol, or with AF together with a thermal protocol (T, TRM or
    CR), the steps are read right only when every line gives the unit of its
    step in its comment field: otherwise every step would be written as the
    NRM (no protocol) or as thermal (AF with thermal). The Shaw protocol needs
    its four fields.
    """
    units = _sio_step_units(lines)
    told_apart = bool(units) and all(units)
    thermal = [code for code in ('T', 'TRM', 'CR') if code in codes]
    if not codes and not told_apart:
        return ("codelist is required: the file does not say how its steps were made, and without a protocol "
                "every step would be written as the NRM. Give the protocols of the file, e.g. codelist='AF' "
                "or codelist='T'")
    if 'AF' in codes and thermal and not told_apart:
        return ("codelist {} has AF demagnetization and a thermal protocol ({}), but the lines of the file do "
                "not give the unit of their steps (C or mT), so every step would be read as thermal: convert "
                "the AF steps with codelist='AF' and the thermal steps with codelist='{}', from separate "
                "files".format(':'.join(codes), ', '.join(thermal), ':'.join(c for c in codes if c != 'AF')))
    if 'S' in codes:
        missing = [name for name, value in (('labfield', labfield), ('peakfield', peakfield),
                                            ('arm_labfield', arm_labfield), ('trm_peakT', trm_peakT))
                   if value in (None, '') or (name in ('labfield', 'peakfield') and not float(value))]
        if missing:
            return ("the Shaw protocol (codelist='S') needs {}: labfield, the DC field of the TRM step "
                    "(microtesla); peakfield, the peak AF field of the ARM steps (mT); arm_labfield, the DC "
                    "field of the ARM steps (microtesla); and trm_peakT, the temperature of the total TRM "
                    "step (Celsius)".format(', '.join(missing)))
    return ''


def sio(mag_file, dir_path=".", input_dir_path="",
        meas_file="measurements.txt", spec_file="specimens.txt",
        samp_file="samples.txt", site_file="sites.txt", loc_file="locations.txt",
        samp_infile="", institution="", syn=False, syntype="", instrument="",
        labfield=0, phi=None, theta=None, peakfield=0,
        specnum=0, samp_con='1', location="unknown", lat="", lon="",
        noave=False, codelist="", cooling_rates="", coil='', timezone="UTC",
        user="", arm_labfield=None, trm_peakT=None):
    """
    converts Scripps Institution of Oceanography measurement files to MagIC data base model 3.0

    Parameters
    _________
    magfile : input measurement file
    dir_path : output directory path, default "."
    input_dir_path : input file directory IF different from dir_path, default ""
    meas_file : output file measurement file name, default "measurements.txt"
    spec_file : output file specimen file name, default "specimens.txt"
    samp_file : output file sample file name, default "samples.tt"
    site_file : output file site file name, default "sites.txt"
    loc_file : output file location file name, default "locations.txt"
    samp_infile : output file to append to, default ""
    syn : if True, this is a synthetic specimen, default False
    syntype :  sample material type, default ""
    instrument : instrument on which the measurements were made (e.g., "SIO-2G"), default ""
    labfield : lab field in microtesla for TRM, default 0
    phi, theta : direction of lab field in specimen coordinates [-1,-1 for anisotropy experiments].
        When not given it is inferred from the data (the mean direction of the pTRMs gained
        at the in-field steps, the nearest coordinate axis when within 15 degrees of it), with
        a warning; when it cannot be, 0, -90: a field along -z, the direction this converter
        writes for SIO files that record their field in the comment (instruments SIO-bubba
        and SIO-flo)
    peakfield : peak af field in mT for ARM, default 0
    specnum : number of terminal characters distinguishing specimen from sample, default 0
    samp_con :  sample/site naming convention, default '1'
            "1" XXXXY: where XXXX is an arbitr[ary length site designation and Y
                is the single character sample designation.  e.g., TG001a is the
                first sample from site TG001.    [default]
            "2" XXXX-YY: YY sample from site XXXX (XXX, YY of arbitrary length)
            "3" XXXX.YY: YY sample from site XXXX (XXX, YY of arbitrary length)
            "4-Z" XXXX[YYY]:  YYY is sample designation with Z characters from site XXX
            "5" site name same as sample
            "6" site is entered under a separate column NOT CURRENTLY SUPPORTED
            "7-Z" [XXXX]YYY:  XXXX is site designation with Z characters with sample name XXXXYYYY
            NB: all others you will have to customize your self
                 or e-mail ltauxe@ucsd.edu for help.

            "8" synthetic - has no site name
            "9" ODP naming convention
    location : location name for study, default "unknown"
    lat : latitude of sites, default ""
    lon : longitude of sites, default ""
    noave : boolean, if False, average replicates, default False
    codelist : colon delimited string of lab protocols (e.g., codelist="AF"), required
        unless every line of the file gives the unit of its step (C or mT) in
        its comment field (the newest SIO format)
        AF:  af demag
        T: thermal including thellier but not trm acquisition
            AF with T (or TRM or CR) is refused unless every line gives the
            unit of its step: the steps of older files are written the same
            way for both and would all be read as thermal
        S: Shaw method (needs labfield, peakfield, arm_labfield and trm_peakT).
            The steps are coded XXX.0Y: 0.00 the NRM, XXX.00 the AF
            demagnetization of the NRM, 0.01 the first ARM, XXX.01 its AF
            demagnetization, 0.02 the total TRM, XXX.02 its AF
            demagnetization, 0.03 the second ARM and XXX.03 its AF
            demagnetization (XXX the peak AF field in mT)
        I: IRM (acquisition)
        N: NRM only
        TRM: trm acquisition
        ANI: anisotropy experiment
        D: double AF demag
        G: triple AF demag (GRM protocol)
        CR: cooling rate experiment.
            The treatment coding of the measurement file should be: XXX.00,XXX.10, XXX.20 ...XX.70 etc. (XXX.00 is optional)
            where XXX in the temperature and .10,.20... are running numbers of the cooling rates steps.
            XXX.00 is optional zerofield baseline. XXX.70 is alteration check.
            syntax in sio_magic is: -LP CR xxx,yyy,zzz,..... xxx -A
            where xxx, yyy, zzz...xxx  are cooling time in [K/minutes], separated by comma, ordered at the same order as XXX.10,XXX.20 ...XX.70
            if you use a zerofield step then no need to specify the cooling rate for the zerofield
            It is important to add to the command line the -A option so the measurements will not be averaged.
            But users need to make sure that there are no duplicate measurements in the file
    cooling_rates :  cooling rate in K/sec for cooling rate dependence studies (K/minutes)
            in comma separated list for each cooling rate (e.g., "43.6,1.3,43.6")
    coil : 1,2, or 3 unist of IRM field in volts using ASC coil #1,2 or 3
        the fast and slow experiments in comma separated string (e.g., fast:  43.6 K/min,  slow:  1.3 K/min)
    timezone : timezone of date/time string in comment string, default "UTC"
    user : analyst, default ""
    arm_labfield : DC field of the ARM steps of a Shaw experiment, in microtesla
    trm_peakT : temperature of the total TRM step of a Shaw experiment, in Celsius

    Returns
    -------
    (True, measurements file name), or (False, why it was not converted)

    Effects
    _______
    creates MagIC formatted tables
    """

    # initialize some stuff
    methcode = "LP-NO"
    pTRM, MD = 0, 0
    dec = [315, 225, 180, 135, 45, 90, 270, 270, 270, 90, 180, 180, 0, 0, 0]
    inc = [0, 0, 0, 0, 0, -45, -45, 0, 45, 45, 45, -45, -90, -45, 45]
    tdec = [0, 90, 0, 180, 270, 0, 0, 90, 0]
    tinc = [0, 0, 90, 0, 0, -90, 0, 0, 90]
    missing = 1
    demag = "N"
    citations = 'This study'
    fmt = 'old'
    Samps = []
    trm = 0
    irm = 0

    # get args
    input_dir_path, output_dir_path = pmag.fix_directories(input_dir_path, dir_path)
    # measurement outfile
    meas_file = pmag.resolve_file_name(meas_file, output_dir_path)
    spec_file = pmag.resolve_file_name(spec_file, output_dir_path)
    samp_file = pmag.resolve_file_name(samp_file, output_dir_path)
    site_file = pmag.resolve_file_name(site_file, output_dir_path)
    loc_file = pmag.resolve_file_name(loc_file, output_dir_path)
    mag_file = pmag.resolve_file_name(mag_file, input_dir_path)
    labfield = float(labfield) * 1e-6
    # not given: written as nan and inferred from the data
    infer_direction = phi in (None, "") or theta in (None, "")
    if infer_direction:
        phi, theta = np.nan, np.nan
    phi = float(phi)
    theta = float(theta)
    peakfield = float(peakfield) * 1e-3
    specnum = int(specnum)
    samp_con = str(samp_con)

    # make sure all initial values are correctly set up (whether they come from the command line or a GUI)
    if samp_infile:
        Samps, file_type = pmag.magic_read(samp_infile)
    if coil:
        coil = str(coil)
        methcode = "LP-IRM"
        irmunits = "V"
        if coil not in ["1", "2", "3"]:
            print(__doc__)
            print('not a valid coil specification')
            return False, '{} is not a valid coil specification'.format(coil)
    if mag_file:
        lines = pmag.open_file(mag_file)
        if not lines:
            print("you must provide a valid mag_file")
            return False, "you must provide a valid mag_file"
    if not mag_file:
        print(__doc__)
        print("mag_file field is required option")
        return False, "mag_file field is required option"
    if specnum != 0:
        specnum = -specnum
    samp_con, Z, message = pmag.parse_samp_con(samp_con)
    if message:
        print(message)
        return False, message

    codes = codelist.split(':') if codelist else []
    # an IRM coil reads the steps as IRM fields without a protocol
    message = _sio_protocol_problem(lines, codes or (['I'] if coil else []), labfield, peakfield,
                                    arm_labfield, trm_peakT)
    if message:
        print("-E- " + message)
        return False, message
    if codelist:
        if "AF" in codes:
            demag = 'AF'
            if'-dc' not in sys.argv:
                methcode = "LT-AF-Z"
            if'-dc' in sys.argv:
                methcode = "LT-AF-I"
        if "T" in codes:
            demag = "T"
            if '-dc' not in sys.argv:
                methcode = "LT-T-Z"
            if '-dc' in sys.argv:
                methcode = "LT-T-I"
        if "I" in codes:
            methcode = "LP-IRM"
            irmunits = "mT"
        if "I3d" in codes:
            methcode = "LT-T-Z:LP-IRM-3D"
        if "S" in codes:
            demag = "S"
            methcode = "LP-PI-TRM:LP-PI-ALT-AFARM"
            trm_labfield = labfield
            arm_labfield = float(arm_labfield) * 1e-6  # microtesla to tesla
            trm_peakT = float(trm_peakT) + 273  # convert to kelvin
        if "G" in codes:
            methcode = "LT-AF-G"
        if "D" in codes:
            methcode = "LT-AF-D"
        if "TRM" in codes:
            demag = "T"
            trm = 1
        if "CR" in codes:
            demag = "T"
            cooling_rate_experiment = 1
            # command_line does not exist in this code
            cooling_rates_list = cooling_rates.split(',')
            # if command_line:
            #    ind=sys.argv.index("CR")
            #    cooling_rates=sys.argv[ind+1]
            #    cooling_rates_list=cooling_rates.split(',')
            # else:
            #    cooling_rates_list=str(cooling_rates).split(',')
    if demag == "T" and "ANI" in codes:
        methcode = "LP-AN-TRM"
    if demag == "T" and "CR" in codes:
        methcode = "LP-CR-TRM"
    if demag == "AF" and "ANI" in codes:
        methcode = "LP-AN-ARM"
        if labfield == 0:
            labfield = 50e-6
        if peakfield == 0:
            peakfield = .180

    MeasRecs, SpecRecs, SampRecs, SiteRecs, LocRecs = [], [], [], [], []
    version_num = pmag.get_version()

    ##################################

    for line in lines:
        instcode = ""
        if len(line) > 2:
            MeasRec, SpecRec, SampRec, SiteRec, LocRec = {}, {}, {}, {}, {}
            MeasRec['software_packages'] = version_num
            MeasRec["description"] = ""
            MeasRec["treat_temp"] = '%8.3e' % (273)  # room temp in kelvin
            MeasRec["meas_temp"] = '%8.3e' % (273)  # room temp in kelvin
            MeasRec["treat_ac_field"] = '0'
            MeasRec["treat_dc_field"] = '0'
            MeasRec["treat_dc_field_phi"] = '0'
            MeasRec["treat_dc_field_theta"] = '0'
            meas_type = "LT-NO"
            rec = line.split()
            #try:
            #    float(rec[0])
            #    print("No specimen name for line #%d in the measurement file" %
            #          lines.index(line))
            #    continue
            #except ValueError:
            #    pass
            if rec[1] == ".00":
                rec[1] = "0.00"
            treat = rec[1].split('.')
            if methcode == "LP-IRM":
                if irmunits == 'mT':
                    labfield = float(treat[0])*1e-3
                else:
                    labfield = pmag.getfield(irmunits, coil, treat[0])
                if rec[1][0] != "-":
                    phi, theta = 0., 90.
                else:
                    phi, theta = 0., -90.
                meas_type = "LT-IRM"
                MeasRec["treat_dc_field"] = '%8.3e' % (labfield)
                MeasRec["treat_dc_field_phi"] = '%7.1f' % (phi)
                MeasRec["treat_dc_field_theta"] = '%7.1f' % (theta)
            if len(rec) > 6:
                # break e.g., 10/15/02;7:45 indo date and time
                code1 = rec[6].split(';')
                if len(code1) == 2:  # old format with AM/PM
                    missing = 0
                    code2 = code1[0].split('/')  # break date into mon/day/year
                    # break e.g., AM;C34;200  into time;instr/axes/measuring pos;number of measurements
                    code3 = rec[7].split(';')
                    yy = int(code2[2])
                    if yy < 90:
                        yyyy = str(2000+yy)
                    else:
                        yyyy = str(1900+yy)
                    mm = int(code2[0])
                    if mm < 10:
                        mm = "0"+str(mm)
                    else:
                        mm = str(mm)
                    dd = int(code2[1])
                    if dd < 10:
                        dd = "0"+str(dd)
                    else:
                        dd = str(dd)
                    time = code1[1].split(':')
                    hh = int(time[0])
                    if code3[0] == "PM" and hh<12:
                        hh = hh+12
                    if hh < 10:
                        hh = "0"+str(hh)
                    else:
                        hh = str(hh)
                    min = int(time[1])
                    if min < 10:
                        min = "0"+str(min)
                    else:
                        min = str(min)
                    dt = yyyy+":"+mm+":"+dd+":"+hh+":"+min+":00"
                    local = pytz.timezone(timezone)
                    naive = datetime.datetime.strptime(dt, "%Y:%m:%d:%H:%M:%S")
                    local_dt = local.localize(naive, is_dst=None)
                    utc_dt = local_dt.astimezone(pytz.utc)
                    MeasRec["timestamp"] = utc_dt.strftime(
                        "%Y-%m-%dT%H:%M:%S")+"Z"
                    if instrument == "":
                        if code3[1][0] == 'C':
                            instcode = 'SIO-bubba'
                        if code3[1][0] == 'G':
                            instcode = 'SIO-flo'
                    else:
                        instcode = ''
                    MeasRec["meas_n_orient"] = code3[1][2]
                elif len(code1) > 2:  # newest format (cryo7 or later)
                    if "LP-AN-ARM" not in methcode:
                        labfield = 0
                    fmt = 'new'
                    date = code1[0].split('/')  # break date into mon/day/year
                    yy = int(date[2])
                    if yy < 90:
                        yyyy = str(2000+yy)
                    else:
                        yyyy = str(1900+yy)
                    mm = int(date[0])
                    if mm < 10:
                        mm = "0"+str(mm)
                    else:
                        mm = str(mm)
                    dd = int(date[1])
                    if dd < 10:
                        dd = "0"+str(dd)
                    else:
                        dd = str(dd)
                    time = code1[1].split(':')
                    hh = int(time[0])
                    if hh < 10:
                        hh = "0"+str(hh)
                    else:
                        hh = str(hh)
                    min = int(time[1])
                    if min < 10:
                        min = "0"+str(min)
                    else:
                        min = str(min)
                    dt = yyyy+":"+mm+":"+dd+":"+hh+":"+min+":00"
                    local = pytz.timezone(timezone)
                    naive = datetime.datetime.strptime(dt, "%Y:%m:%d:%H:%M:%S")
                    local_dt = local.localize(naive, is_dst=None)
                    utc_dt = local_dt.astimezone(pytz.utc)
                    MeasRec["timestamp"] = utc_dt.strftime(
                        "%Y-%m-%dT%H:%M:%S")+"Z"
                    if instrument == "":
                        if code1[6][0] == 'C':
                            instcode = 'SIO-bubba'
                        if code1[6][0] == 'G':
                            instcode = 'SIO-flo'
                    else:
                        instcode = ''
                    if len(code1) > 1:
                        MeasRec["meas_n_orient"] = code1[6][2]
                    else:
                        # takes care of awkward format with bubba and flo being different
                        MeasRec["meas_n_orient"] = code1[7]
                    if user == "":
                        user = code1[5]
                    if code1[2][-1].upper() == 'C':
                        demag = "T"
                        if code1[4] == 'microT' and float(code1[3]) != 0. and "LP-AN-ARM" not in methcode:
                            labfield = float(code1[3])*1e-6
                    if code1[2] == 'mT' and methcode != "LP-IRM":
                        demag = "AF"
                        if code1[4] == 'microT' and float(code1[3]) != 0.:
                            labfield = float(code1[3])*1e-6
                    if code1[4] == 'microT' and labfield != 0. and meas_type != "LT-IRM":
                        phi, theta = 0., -90.
                        if demag == "T":
                            meas_type = "LT-T-I"
                        if demag == "AF":
                            meas_type = "LT-AF-I"
                        MeasRec["treat_dc_field"] = '%8.3e' % (labfield)
                        MeasRec["treat_dc_field_phi"] = '%7.1f' % (phi)
                        MeasRec["treat_dc_field_theta"] = '%7.1f' % (theta)
                    if code1[4] == '' or labfield == 0. and meas_type != "LT-IRM":
                        if demag == 'T':
                            meas_type = "LT-T-Z"
                        if demag == "AF":
                            meas_type = "LT-AF-Z"
                        MeasRec["treat_dc_field"] = '0'
            if not syn:
                specimen = rec[0]
                MeasRec["specimen"] = specimen
                if specnum != 0:
                    sample = rec[0][:specnum]
                else:
                    sample = rec[0]
                if samp_infile and Samps:  # if samp_infile was provided AND yielded sample data
                    samp = pmag.get_dictitem(Samps, 'sample', sample, 'T')
                    if len(samp) > 0:
                        location = samp[0]["location"]
                        site = samp[0]["site"]
                    else:
                        location = ''
                        site = ''
                else:
                    site = pmag.parse_site(sample, samp_con, Z)
                if location != '' and location not in [x['location'] if 'location' in list(x.keys()) else '' for x in LocRecs]:
                    LocRec['location'] = location
                    LocRec['lat_n'] = lat
                    LocRec['lat_s'] = lat
                    LocRec['lon_e'] = lon
                    LocRec['lon_w'] = lon
                    LocRecs.append(LocRec)
                if site != '' and site not in [x['site'] if 'site' in list(x.keys()) else '' for x in SiteRecs]:
                    SiteRec['location'] = location
                    SiteRec['site'] = site
                    SiteRec['lat'] = lat
                    SiteRec['lon'] = lon
                    SiteRecs.append(SiteRec)
                if sample != '' and sample not in [x['sample'] if 'sample' in list(x.keys()) else '' for x in SampRecs]:
                    SampRec['site'] = site
                    SampRec['sample'] = sample
                    SampRecs.append(SampRec)
                if specimen != '' and specimen not in [x['specimen'] if 'specimen' in list(x.keys()) else '' for x in SpecRecs]:
                    SpecRec["specimen"] = specimen
                    SpecRec['sample'] = sample
                    SpecRecs.append(SpecRec)
            else:
                specimen = rec[0]
                MeasRec["specimen"] = specimen
                if specnum != 0:
                    sample = rec[0][:specnum]
                else:
                    sample = rec[0]
                site = pmag.parse_site(sample, samp_con, Z)
                if location != '' and location not in [x['location'] if 'location' in list(x.keys()) else '' for x in LocRecs]:
                    LocRec['location'] = location
                    LocRec['lat_n'] = lat
                    LocRec['lat_s'] = lat
                    LocRec['lon_e'] = lon
                    LocRec['lon_w'] = lon
                    LocRecs.append(LocRec)
                if site != '' and site not in [x['site'] if 'site' in list(x.keys()) else '' for x in SiteRecs]:
                    SiteRec['location'] = location
                    SiteRec['site'] = site
                    SiteRec['lat'] = lat
                    SiteRec['lon'] = lon
                    SiteRecs.append(SiteRec)
                if sample != '' and sample not in [x['sample'] if 'sample' in list(x.keys()) else '' for x in SampRecs]:
                    SampRec['site'] = site
                    SampRec['sample'] = sample
                    SampRecs.append(SampRec)
                if specimen != '' and specimen not in [x['specimen'] if 'specimen' in list(x.keys()) else '' for x in SpecRecs]:
                    SpecRec["specimen"] = specimen
                    SpecRec['sample'] = sample
                    SpecRecs.append(SpecRec)
                SampRec["institution"] = institution
                SampRec["material_type"] = syntype
            # MeasRec["sample"]=sample
            if float(rec[1]) == 0:
                pass
            elif demag == "AF":
                if methcode != "LP-AN-ARM":
                    MeasRec["treat_ac_field"] = '%8.3e' % (
                        float(rec[1])*1e-3)  # peak field in tesla
                    if meas_type == "LT-AF-Z":
                        MeasRec["treat_dc_field"] = '0'
                else:  # AARM experiment
                    if treat[1][0] == '0':
                        meas_type = "LT-AF-Z:LP-AN-ARM:"
                        MeasRec["treat_ac_field"] = '%8.3e' % (
                            peakfield)  # peak field in tesla
                        MeasRec["treat_dc_field"] = '%8.3e' % (0)
                        if labfield != 0 and methcode != "LP-AN-ARM":
                            print(
                                "Warning - inconsistency in mag file with lab field - overriding file with 0")
                    else:
                        meas_type = "LT-AF-I:LP-AN-ARM"
                        ipos = int(treat[0])-1
                        MeasRec["treat_dc_field_phi"] = '%7.1f' % (dec[ipos])
                        MeasRec["treat_dc_field_theta"] = '%7.1f' % (inc[ipos])
                        MeasRec["treat_dc_field"] = '%8.3e' % (labfield)
                        MeasRec["treat_ac_field"] = '%8.3e' % (
                            peakfield)  # peak field in tesla
            elif demag == "T" and methcode == "LP-AN-TRM":
                MeasRec["treat_temp"] = '%8.3e' % (
                    float(treat[0])+273.)  # temp in kelvin
                if treat[1][0] == '0':
                    meas_type = "LT-T-Z:LP-AN-TRM"
                    MeasRec["treat_dc_field"] = '%8.3e' % (0)
                    MeasRec["treat_dc_field_phi"] = '0'
                    MeasRec["treat_dc_field_theta"] = '0'
                else:
                    MeasRec["treat_dc_field"] = '%8.3e' % (labfield)
                    if treat[1][0] == '7':  # alteration check as final measurement
                        meas_type = "LT-PTRM-I:LP-AN-TRM"
                    else:
                        meas_type = "LT-T-I:LP-AN-TRM"

                    # find the direction of the lab field in two ways:
                    # (1) using the treatment coding (XX.1=+x, XX.2=+y, XX.3=+z, XX.4=-x, XX.5=-y, XX.6=-z)
                    ipos_code = int(treat[1][0])-1
                    # (2) using the magnetization
                    DEC = float(rec[4])
                    INC = float(rec[5])
                    if INC < 45 and INC > -45:
                        if DEC > 315 or DEC < 45:
                            ipos_guess = 0
                        if DEC > 45 and DEC < 135:
                            ipos_guess = 1
                        if DEC > 135 and DEC < 225:
                            ipos_guess = 3
                        if DEC > 225 and DEC < 315:
                            ipos_guess = 4
                    else:
                        if INC > 45:
                            ipos_guess = 2
                        if INC < -45:
                            ipos_guess = 5
                    # prefer the guess over the code
                    ipos = ipos_guess
                    MeasRec["treat_dc_field_phi"] = '%7.1f' % (tdec[ipos])
                    MeasRec["treat_dc_field_theta"] = '%7.1f' % (tinc[ipos])
                    # check it
                    if ipos_guess != ipos_code and treat[1][0] != '7':
                        print("-E- ERROR: check specimen %s step %s, ATRM measurements, coding does not match the direction of the lab field!" %
                              (rec[0], ".".join(list(treat))))

            elif demag == "S":  # Shaw experiment
                if treat[1][1] == '0':
                    if int(treat[0]) != 0:
                        MeasRec["treat_ac_field"] = '%8.3e' % (
                            float(treat[0])*1e-3)  # AF field in tesla
                        MeasRec["treat_dc_field"] = '0'
                        meas_type = "LT-AF-Z"  # first AF
                    else:
                        meas_type = "LT-NO"
                        MeasRec["treat_ac_field"] = '0'
                        MeasRec["treat_dc_field"] = '0'
                elif treat[1][1] == '1':
                    if int(treat[0]) == 0:
                        MeasRec["treat_ac_field"] = '%8.3e' % (
                            peakfield)  # peak field in tesla
                        MeasRec["treat_dc_field"] = '%8.3e' % (arm_labfield)
                        MeasRec["treat_dc_field_phi"] = '%7.1f' % (phi)
                        MeasRec["treat_dc_field_theta"] = '%7.1f' % (theta)
                        meas_type = "LT-AF-I"
                    else:
                        MeasRec["treat_ac_field"] = '%8.3e' % (
                            float(treat[0])*1e-3)  # AF field in tesla
                        MeasRec["treat_dc_field"] = '0'
                        meas_type = "LT-AF-Z"
                elif treat[1][1] == '2':
                    if int(treat[0]) == 0:
                        MeasRec["treat_ac_field"] = '0'
                        MeasRec["treat_dc_field"] = '%8.3e' % (trm_labfield)
                        MeasRec["treat_dc_field_phi"] = '%7.1f' % (phi)
                        MeasRec["treat_dc_field_theta"] = '%7.1f' % (theta)
                        MeasRec["treat_temp"] = '%8.3e' % (trm_peakT)
                        meas_type = "LT-T-I"
                    else:
                        MeasRec["treat_ac_field"] = '%8.3e' % (
                            float(treat[0])*1e-3)  # AF field in tesla
                        MeasRec["treat_dc_field"] = '0'
                        meas_type = "LT-AF-Z"
                elif treat[1][1] == '3':
                    if int(treat[0]) == 0:
                        MeasRec["treat_ac_field"] = '%8.3e' % (
                            peakfield)  # peak field in tesla
                        MeasRec["treat_dc_field"] = '%8.3e' % (arm_labfield)
                        MeasRec["treat_dc_field_phi"] = '%7.1f' % (phi)
                        MeasRec["treat_dc_field_theta"] = '%7.1f' % (theta)
                        meas_type = "LT-AF-I"
                    else:
                        MeasRec["treat_ac_field"] = '%8.3e' % (
                            float(treat[0])*1e-3)  # AF field in tesla
                        MeasRec["treat_dc_field"] = '0'
                        meas_type = "LT-AF-Z"

            # Cooling rate experient # added by rshaar
            elif demag == "T" and methcode == "LP-CR-TRM":
                MeasRec["treat_temp"] = '%8.3e' % (
                    float(treat[0])+273.)  # temp in kelvin
                if treat[1][0] == '0':
                    meas_type = "LT-T-Z:LP-CR-TRM"
                    MeasRec["treat_dc_field"] = '%8.3e' % (0)
                    MeasRec["treat_dc_field_phi"] = '0'
                    MeasRec["treat_dc_field_theta"] = '0'
                else:
                    MeasRec["treat_dc_field"] = '%8.3e' % (labfield)
                    if treat[1][0] == '7':  # alteration check as final measurement
                        meas_type = "LT-PTRM-I:LP-CR-TRM"
                    else:
                        meas_type = "LT-T-I:LP-CR-TRM"
                    MeasRec["treat_dc_field_phi"] = '%7.1f' % (
                        phi)  # labfield phi
                    MeasRec["treat_dc_field_theta"] = '%7.1f' % (
                        theta)  # labfield theta

                    indx = int(treat[1][0])-1
                    # alteration check matjed as 0.7 in the measurement file
                    if indx == 6:
                        cooling_time = cooling_rates_list[-1]
                    else:
                        cooling_time = cooling_rates_list[indx]
                    MeasRec["description"] = "cooling_rate" + \
                        ":"+cooling_time+":"+"K/min"
                    noave = 1
            elif demag != 'N':
                if len(treat) == 1:
                    treat.append('0')
                MeasRec["treat_temp"] = '%8.3e' % (
                    float(treat[0])+273.)  # temp in kelvin
                if trm == 0:  # demag=T and not trmaq
                    if treat[1][0] == '0':
                        meas_type = "LT-T-Z"
                    else:
                        # labfield in tesla (convert from microT)
                        MeasRec["treat_dc_field"] = '%8.3e' % (labfield)
                        MeasRec["treat_dc_field_phi"] = '%7.1f' % (
                            phi)  # labfield phi
                        MeasRec["treat_dc_field_theta"] = '%7.1f' % (
                            theta)  # labfield theta
                        if treat[1][0] == '1':
                            meas_type = "LT-T-I"  # in-field thermal step
                        if treat[1][0] == '2':
                            meas_type = "LT-PTRM-I"  # pTRM check
                            pTRM = 1
                        if treat[1][0] == '3':
                            # this is a zero field step
                            MeasRec["treat_dc_field"] = '0'
                            meas_type = "LT-PTRM-MD"  # pTRM tail check
                else:
                    labfield = float(treat[1])*1e-6
                    # labfield in tesla (convert from microT)
                    MeasRec["treat_dc_field"] = '%8.3e' % (labfield)
                    MeasRec["treat_dc_field_phi"] = '%7.1f' % (
                        phi)  # labfield phi
                    MeasRec["treat_dc_field_theta"] = '%7.1f' % (
                        theta)  # labfield theta
                    meas_type = "LT-T-I:LP-TRM"  # trm acquisition experiment

            MeasRec["dir_csd"] = rec[2]
            MeasRec["magn_moment"] = '%10.3e' % (
                float(rec[3])*1e-3)  # moment in Am^2 (from emu)
            MeasRec["dir_dec"] = rec[4]
            MeasRec["dir_inc"] = rec[5]
            MeasRec["instrument_codes"] = instcode
            MeasRec["analysts"] = user
            MeasRec["citations"] = citations
            if "LP-IRM-3D" in methcode:
                meas_type = methcode
            # MeasRec["method_codes"]=methcode.strip(':')
            MeasRec["method_codes"] = meas_type
            MeasRec["quality"] = 'g'
            if 'std' in rec[0]:
                MeasRec["standard"] = 's'
            else:
                MeasRec["standard"] = 'u'
            MeasRec["treat_step_num"] = 0
            # print MeasRec['treat_temp']
            MeasRecs.append(MeasRec)

    if infer_direction:
        _fill_lab_field_direction(MeasRecs, os.path.basename(mag_file), fallback=(0., -90.))
    MeasOuts = pmag.measurements_methods3(MeasRecs, noave=noave)
    _fill_required_codes(SpecRecs, SampRecs, MeasOuts)
    con = cb.Contribution(output_dir_path, read_tables=[])

    # create MagIC tables
    con.add_magic_table_from_data(dtype='specimens', data=SpecRecs)
    con.add_magic_table_from_data(dtype='samples', data=SampRecs)
    con.add_magic_table_from_data(dtype='sites', data=SiteRecs)
    con.add_magic_table_from_data(dtype='locations', data=LocRecs)
    #for rec in MeasRecs: 
    #    print (float(rec['treat_temp'])-273,rec['method_codes'])
    #for rec in MeasOuts:
    #    print (float(rec['treat_temp'])-273,rec['method_codes'])

#    MeasOuts = pmag.measurements_methods3(MeasRecs, noave)
    con.add_magic_table_from_data(dtype='measurements', data=MeasOuts)
    # write MagIC tables to file
    con.tables['specimens'].write_magic_file(custom_name=spec_file,dir_path=dir_path)
    con.tables['samples'].write_magic_file(custom_name=samp_file,dir_path=dir_path)
    con.tables['sites'].write_magic_file(custom_name=site_file,dir_path=dir_path)
    con.tables['locations'].write_magic_file(custom_name=loc_file,dir_path=dir_path)
    meas_file = con.tables['measurements'].write_magic_file(
        custom_name=meas_file,dir_path=dir_path)
    return True, meas_file


### s_magic conversion

def s_magic(sfile, anisfile="specimens.txt", dir_path=".", atype="AMS",
            coord_type="s", sigma=False, samp_con="1", specnum=0,
            location="unknown", spec="unknown", sitename="",
            user="", data_model_num=3, name_in_file=False, input_dir_path=""):
    """
    converts .s format data to measurements  format.

    Parameters
    ----------
    sfile : str
       .s format file, required
    anisfile : str
        specimen filename, default 'specimens.txt'
    dir_path : str
        output directory, default "."
    atype : str
        anisotropy type (AMS, AARM, ATRM, default AMS)
    coord_type : str
       coordinate system ('s' for specimen, 't' for tilt-corrected,
       or 'g' for geographic, default 's')
    sigma : bool
       if True, last column has sigma, default False
    samp_con : str
        sample/site naming convention, default '1', see info below
    specnum : int
        number of characters to designate a specimen, default 0
    location : str
        location name, default "unknown"
    spec : str
        specimen name of lines without one (name_in_file False), default
        "unknown". When the file has more than one such line, each is a
        specimen of its own, named spec_1, spec_2 ... in the order of the
        lines (with a warning); their sample and site are read from spec
    sitename : str
        site of every specimen of the file; when given, it is used in place of
        the site read from the sample names with samp_con. Default "": the site
        is read with samp_con
    user : str
        user name, default ""
    data_model_num : int
        MagIC data model 2 or 3, default 3
    name_in_file : bool
        first entry of each line is specimen name, default False
    input_dir_path : input directory path IF different from dir_path, default ""

    Returns
    ---------
    Tuple : (True or False indicating if conversion was successful, meas_file name written)


    Input format
    --------
        X11,X22,X33,X12,X23,X13  (.s format file)
        X11,X22,X33,X12,X23,X13,sigma (.s format file with -sig option)
        SID, X11,X22,X33,X12,X23,X13  (.s format file with -n option)

    Info
    --------
    Sample naming convention:
        [1] XXXXY: where XXXX is an arbitrary length site designation and Y
            is the single character sample designation.  e.g., TG001a is the
            first sample from site TG001.    [default]
        [2] XXXX-YY: YY sample from site XXXX (XXX, YY of arbitrary length)
        [3] XXXX.YY: YY sample from site XXXX (XXX, YY of arbitrary length)
        [4-Z] XXXX[YYY]:  YYY is sample designation with Z characters from site XXX
        [5] site name = sample name
        [6] site name entered in site_name column in the orient.txt format input file  -- NOT CURRENTLY SUPPORTED
        [7-Z] [XXX]YYY:  XXX is site designation with Z characters from samples  XXXYYY


    """
    con, Z = "", 1
    if samp_con:
        samp_con = str(samp_con)
        samp_con, Z, message = pmag.parse_samp_con(samp_con)
        if message:
            print(message)
            return False, message
        if samp_con == '6':
            print("option [6] is not currently supported")
            return False, "naming convention option [6] is not currently supported"
    else:
        samp_con = con


    coord_dict = {'s': '-1', 't': '100', 'g': '0'}
    coord = coord_dict.get(coord_type, '-1')
    specnum = -specnum

    if data_model_num == 2:
        specimen_col = "er_specimen_name"
        sample_col = "er_sample_name"
        site_col = "er_site_name"
        loc_col = "er_location_name"
        citation_col = "er_citation_names"
        analyst_col = "er_analyst_mail_names"
        aniso_type_col = "anisotropy_type"
        experiment_col = "magic_experiment_names"
        sigma_col = "anisotropy_sigma"
        unit_col = "anisotropy_unit"
        tilt_corr_col = "anisotropy_tilt_correction"
        method_col = "magic_method_codes"
        outfile_type = "rmag_anisotropy"
    else:
        specimen_col = "specimen"
        sample_col = "sample"
        site_col = "site"
        loc_col = "location"
        citation_col = "citations"
        analyst_col = "analysts"
        aniso_type_col = "aniso_type"
        experiment_col = "experiments"
        sigma_col = "aniso_s_sigma"
        unit_col = "aniso_s_unit"
        tilt_corr_col = "aniso_tilt_correction"
        method_col = "method_codes"
        outfile_type = "specimens"
    # get down to bidness
    input_dir_path, dir_path = pmag.fix_directories(input_dir_path, dir_path)
    sfile = pmag.resolve_file_name(sfile, input_dir_path)
    anisfile = pmag.resolve_file_name(anisfile, dir_path)
    try:
        with open(sfile, 'r') as f:
            lines = f.readlines()
    except FileNotFoundError:
        return False, "No such file: {}".format(sfile)
    AnisRecs = []
    citation = "This study"
    lines = [line for line in lines if line.split()]
    # lines without names: each tensor is a specimen of its own, numbered after the name given
    numbered = not name_in_file and len(lines) > 1
    base = spec
    if numbered:
        print("-W- {}: the {} lines have no specimen names; they are named {}_1 to {}_{} in their order, "
              "with the sample and site of {}".format(os.path.basename(sfile), len(lines), base, base, len(lines),
                                                      base))
    # read in data
    for number, line in enumerate(lines, 1):
        AnisRec = {}
        rec = line.split()
        if name_in_file:
            k = 1
            spec = rec[0]
        else:
            k = 0
            spec = "{}_{}".format(base, number) if numbered else base
        trace = float(rec[k])+float(rec[k+1])+float(rec[k+2])
        s1 = '%10.9e' % (float(rec[k]) / trace)
        s2 = '%10.9e' % (float(rec[k+1]) / trace)
        s3 = '%10.9e' % (float(rec[k+2]) / trace)
        s4 = '%10.9e' % (float(rec[k+3]) / trace)
        s5 = '%10.9e' % (float(rec[k+4]) / trace)
        s6 = '%10.9e' % (float(rec[k+5]) / trace)
        AnisRec[citation_col] = citation
        AnisRec[specimen_col] = spec
        name = spec if name_in_file else base
        if specnum != 0:
            AnisRec[sample_col] = name[:specnum]
        else:
            AnisRec[sample_col] = name
        # if samp_con == "6":
        #    for samp in Samps:
        #        if samp['er_sample_name'] == AnisRec["er_sample_name"]:
        #            sitename = samp['er_site_name']
        #            location = samp['er_location_name']
        if sitename:
            site = sitename
        elif samp_con != "":
            site = pmag.parse_site(AnisRec[sample_col], samp_con, Z)
        else:
            site = "unknown"
        AnisRec[loc_col] = location
        AnisRec[site_col] = site
        AnisRec[analyst_col] = user
        if atype == 'AMS':
            AnisRec[aniso_type_col] = "AMS"
            AnisRec[experiment_col] = spec+":LP-X"
        else:
            AnisRec[aniso_type_col] = atype
            AnisRec[experiment_col] = spec+":LP-"+atype
        if data_model_num != 3:
            AnisRec["anisotropy_s1"] = s1
            AnisRec["anisotropy_s2"] = s2
            AnisRec["anisotropy_s3"] = s3
            AnisRec["anisotropy_s4"] = s4
            AnisRec["anisotropy_s5"] = s5
            AnisRec["anisotropy_s6"] = s6
        else:
            AnisRec['aniso_s'] = ":".join(
                [str(s) for s in [s1, s2, s3, s4, s5, s6]])
        if sigma:
            AnisRec[sigma_col] = '%10.8e' % (
                float(rec[k+6]) / trace)
        # the tensor is divided by its trace
        AnisRec[unit_col] = 'Normalized by trace'
        AnisRec[tilt_corr_col] = coord
        # the method codes the other anisotropy converters (kly4s, k15) write
        AnisRec[method_col] = {'AMS': 'LP-X:AE-H:LP-AN-MS', 'AARM': 'LP-AN-ARM',
                               'ATRM': 'LP-AN-TRM'}.get(atype, 'LP-AN')
        AnisRecs.append(AnisRec)
    pmag.magic_write(anisfile, AnisRecs, outfile_type)
    print('data saved in ', anisfile)
    # try to extract location/site/sample info into tables
    con = cb.Contribution(dir_path, custom_filenames={"specimens": anisfile})
    con.propagate_all_tables_info()
    if data_model_num == 3:
        _fill_required_codes_in_contribution(con, citation)
    for table in con.tables:
        if table in ['samples', 'sites', 'locations'] or \
                (table == 'specimens' and data_model_num == 3):
            # add in location name by hand
            if table == 'sites':
                con.tables['sites'].df['location'] = location
            # write_table_to_file leaves out the site and location columns,
            # which are not in the data model 3 specimens table
            con.write_table_to_file(table)
    return True, anisfile


### SUFAR 4 ASC conversion

def _ams_tensor_sign(s, mean=None):
    """
    A susceptibility tensor as a file gives it, in the convention of AGICO
    for one whose principal values are not all positive.

    The file's tensor may be normalized by the trace, by its absolute value
    or by AGICO's norming factor (the mean of the absolute principal
    susceptibilities); every one of these is a multiple of the tensor, which
    is s * 3 mean / trace(s) when the signed mean susceptibility is known.

    Parameters
    ----------
    s : the six elements as the file gives them
    mean : the signed mean susceptibility (SI), when the file gives it

    Returns
    -------
    sign : 1 when the principal values are all positive, -1 when all are
        negative (diamagnetic), 0 when they have both signs
    s : the tensor to write: the file's for a positive one; for a
        diamagnetic one, normalized by the absolute value of its trace
        (trace -1); for a mixed-sign one in SI when the mean is known
        (neither the trace nor any other norm is a meaningful scale), else
        the file's
    unit : aniso_s_unit
    note : the description of a tensor that is not positive ('' otherwise)
    """
    s = np.asarray([float(v) for v in s], dtype=float)
    trace = s[0] + s[1] + s[2]
    try:
        mean = float(mean)
    except (TypeError, ValueError):
        mean = np.nan
    tensor = s * 3 * mean / trace if np.isfinite(mean) and mean != 0 and trace != 0 else s
    w = np.linalg.eigvalsh(np.array([[tensor[0], tensor[3], tensor[5]], [tensor[3], tensor[1], tensor[4]],
                                     [tensor[5], tensor[4], tensor[2]]]))
    mean_text = 'mean susceptibility {:.4g} SI'.format(mean) if np.isfinite(mean) else ''
    if np.all(w > 0):
        return 1, s, 'Normalized by trace', ''
    if np.all(w < 0):
        note = '; '.join(filter(None, [
            'diamagnetic' + (': ' + mean_text if mean_text else ''),
            'tensor normalized by the absolute value of its trace (trace -1)',
            'principal axes in algebraic order, V1 the least negative susceptibility (AGICO Ax1)',
            "P, P', L, F, T from the absolute principal values ordered by magnitude, as AGICO prints them"]))
        return -1, tensor / abs(tensor[0] + tensor[1] + tensor[2]), 'Normalized by trace', note
    note = '; '.join(filter(None, [
        'principal susceptibilities of both signs' + (' (' + mean_text + ')' if mean_text else ''),
        'principal axes in algebraic order', 'no shape parameters']))
    if tensor is s:
        return 0, s, 'Normalized by trace', note + "; tensor as the file gives it, whose trace is {:.4f}".format(trace)
    return 0, tensor, 'SI', note + '; tensor in SI, not normalized'


def _rotate_s(s, angle):
    """
    Rotate a tensor in s format (s1..s6 = x11, x22, x33, x12, x23, x13) by angle
    degrees about the z axis (declinations increase by angle).
    """
    a = pmag.s2a(s)
    r = np.radians(angle)
    R = np.array([[np.cos(r), -np.sin(r), 0.], [np.sin(r), np.cos(r), 0.], [0., 0., 1.]])
    return list(pmag.a2s(R.dot(a).dot(R.T)))


def sufar4(ascfile, meas_output='measurements.txt', spec_infile=None, 
           spec_outfile='specimens.txt', samp_outfile='samples.txt',
           site_outfile='sites.txt', specnum=0, sample_naming_con='1', user="",
           locname="unknown", instrument='', static_15_position_mode=False,
           dir_path='.', input_dir_path='', or_con=False,specname=False,
           preserve_case=False):
    """
    Converts ascii files generated by SUFAR ver.4.0 to MagIC files.

    Parameters
    ----------
    ascfile : str
        input ASC file, required
    meas_output : str
        measurement output filename, default "measurements.txt"
    spec_infile : str
        specimen infile, default None
    specname : bool
        if True, use file name stem for specimen name, if False, read from within file, default = False
    spec_outfile : str
        specimen outfile, default "specimens.txt"
    samp_outfile : str
        sample outfile, default "samples.txt"
    site_outfile : str
        site outfile, default "sites.txt"
    specnum : int
        number of characters to designate a specimen, default 0
    sample_naming_con : str
        sample/site naming convention, default '1', see info below
    user : str
        user name, default ""
    locname : str
        location name, default "unknown"
    instrument : str
        instrument name, default ""
    static_15_position_mode : bool
        specify static 15 position mode - default False (is spinning)
    dir_path : str
        output directory, default "."
    input_dir_path : str
        input file directory IF different from dir_path, default ""
    or_con : int
        Orientation convention (see below), default False: the AGICO
        orientation parameters of each block are used
    preserve_case : bool
        the default is to put names into lower case

    Returns
    --------
    type - Tuple : (True or False indicating if conversion was successful, file name written)

    Info
    --------
    Orientation:
        By default Azi and Dip are read with the AGICO orientation parameters
        (O.P. P1-P4) of each block, as in rs3 and the Remasoft manual: P3 and
        P2 give the azimuth and dip of the 12 o'clock line of the frontal
        side, which are written as the sample azimuth and dip; for P1 = 6 (the
        fiducial mark at 6 o'clock) the opposite line is written; for P1 = 3
        or 9 the specimen tensor is rotated by 30 * P1 degrees about the
        specimen z axis, from the fiducial mark to the 12 o'clock line, which
        the description of the record says. P4 is 0 if the bedding (F1) is
        given as dip direction/dip, 90 if as strike (right-hand rule)/dip.
        P1 and P3 must be 12, 3, 6 or 9, and P2 and P4 0 or 90. If or_con is
        given, Azi and Dip are converted with that convention instead and
        P1-P3 are not used.
    Sample naming convention:
        [1] XXXXY: where XXXX is an arbitrary length site designation and Y
            is the single character sample designation.  e.g., TG001a is the
            first sample from site TG001.    [default]
        [2] XXXX-YY: YY sample from site XXXX (XXX, YY of arbitrary length)
        [3] XXXX.YY: YY sample from site XXXX (XXX, YY of arbitrary length)
        [4-Z] XXXX[YYY]:  YYY is sample designation with Z characters from site XXX
        [5] site name = sample name
        [6] site name entered in site_name column in the orient.txt format input file  -- NOT CURRENTLY SUPPORTED
        [7-Z] [XXX]YYY:  XXX is site designation with Z characters from samples  XXXYYY

    orientation conventions:
        [1] Standard Pomeroy convention of azimuth and hade (degrees from vertical down)
             of the drill direction (field arrow).  lab arrow azimuth= sample_azimuth = mag_azimuth;
             lab arrow dip = sample_dip =-field_dip. i.e. the lab arrow dip is minus the hade.
        [2] Field arrow is the strike  of the plane orthogonal to the drill direction,
             Field dip is the hade of the drill direction.  Lab arrow azimuth = mag_azimuth-90
             Lab arrow dip = -field_dip
        [3] Lab arrow is the same as the drill direction;
             hade was measured in the field.
             Lab arrow azimuth = mag_azimuth; Lab arrow dip = 90-field_dip
        [4] lab azimuth and dip are same as mag_azimuth, field_dip : use this for unoriented samples too
        [5] Same as AZDIP convention explained below -
            azimuth and inclination of the drill direction are mag_azimuth and field_dip;
            lab arrow is as in [1] above.
            lab azimuth is same as mag_azimuth,lab arrow dip=field_dip-90
        [6] Lab arrow azimuth = mag_azimuth-90; Lab arrow dip = 90-field_dip
        [7] see https://pmagpy.github.io/PmagPy-docs/programs/pmag_gui.html#field-and-sampling-information for more information.  You can customize other format yourself, or email ltauxe@ucsd.edu for help.
        [8] Lab arrow azimuth = mag_azimuth-180; Lab arrow dip = 90-field_dip


    """

    citation = 'This study'
    cont = 0
    Z = 1
    AniRecSs, AniRecs, SpecRecs, SampRecs, SiteRecs, MeasRecs = [], [], [], [], [], []
    isspec = '0'
    spin = 0


    # set column names for MagIC 3
    spec_name_col = 'specimen'
    samp_name_col = 'sample'
    site_name_col = 'site'
    loc_name_col = 'location'
    citation_col = 'citations'
    method_col = 'method_codes'
    site_description_col = 'description'
    expedition_col = 'expedition_name'
    instrument_col = 'instrument_codes'
    experiment_col = 'experiments'
    analyst_col = 'analysts'
    quality_col = 'quality'
    aniso_quality_col = 'result_quality'
    meas_standard_col = 'standard'
    meas_description_col = 'description'
    aniso_type_col = 'aniso_type'
    aniso_unit_col = 'aniso_s_unit'
    aniso_n_col = 'aniso_s_n_measurements'
    azimuth_col = 'azimuth'
    spec_volume_col = 'volume'
    samp_dip_col = 'dip'
    bed_dip_col = 'bed_dip'
    bed_dip_direction_col = 'bed_dip_direction'
    chi_vol_col = 'susc_chi_volume'
    aniso_sigma_col = 'aniso_s_sigma'
    aniso_unit_col = 'aniso_s_unit'
    aniso_tilt_corr_col = 'aniso_tilt_correction'
    aniso_description_col = 'description'
    meas_table_name = 'measurements'
    spec_table_name = 'specimens'
    samp_table_name = 'samples'
    site_table_name = 'sites'

    # create full path for files
    input_dir_path, output_dir_path = pmag.fix_directories(input_dir_path, dir_path)
    ascfile_path = os.path.join(input_dir_path, ascfile)
    # initialized but not used
    meas_output = os.path.join(output_dir_path, meas_output)

    spec_outfile = os.path.join(output_dir_path, spec_outfile)
    samp_outfile = os.path.join(output_dir_path, samp_outfile)
    site_outfile = os.path.join(output_dir_path, site_outfile)

    sample_naming_con, Z, message = pmag.parse_samp_con(sample_naming_con)
    if message:
        print(message)
        return False, message

    if static_15_position_mode:
        spin = 0

    if spec_infile:
        if os.path.isfile(os.path.join(input_dir_path, str(spec_infile))):
            # means an er_specimens.txt file has been provided with sample,
            # site, location (etc.) info
            isspec = '1'

    specnum = int(specnum)

    if isspec == "1":
        specs, file_type = pmag.magic_read(spec_infile)

    specnames, sampnames, sitenames = [], [], []

    try:
        file_input = open(ascfile_path, 'r')
    except:
        print('Error opening file: ', ascfile_path)
        return False, 'Error opening file: {}'.format(ascfile_path)
    Data = file_input.readlines()
    file_input.close()
    k = 0
    while k < len(Data):
        line = Data[k]
        words = line.split()
        if "ANISOTROPY" in words:  # first line of data for the spec
            MeasRec, AniRec, SpecRec, SampRec, SiteRec = {}, {}, {}, {}, {}
            bed_dip, dip_direction, rotation = "", "", 0.
            if specname:
                if preserve_case:
                    specimen = ascfile.split('.')[0]+words[0]
                else:
                    specimen = ascfile.split('.')[0].lower()+words[0].lower()
            else:
                if preserve_case:
                    specimen = words[0]
                else:
                    specimen = words[0].lower()
            AniRec[spec_name_col] = specimen
            if isspec == "1":
                for spec in specs:
                    if spec[spec_name_col] == specimen:
                        AniRec[samp_name_col] = spec[samp_name_col]
                        break
            elif isspec == "0":
                if specnum != 0:
                    sampname = specimen[:-specnum]
                else:
                    sampname = specimen
                AniRec[samp_name_col] = sampname
                SpecRec[spec_name_col] = specimen
                SpecRec[samp_name_col] = sampname
                SampRec[samp_name_col] = sampname
                SiteRec[samp_name_col] = sampname
                SiteRec[site_description_col] = 's'
                if sample_naming_con != "9":
                    SampRec[site_name_col] = pmag.parse_site(
                        AniRec[samp_name_col], sample_naming_con, Z)
                    SiteRec[site_name_col] = pmag.parse_site(
                        AniRec[samp_name_col], sample_naming_con, Z)
                else:
                    SampRec[site_name_col] = specimen
                    SiteRec[site_name_col] = specimen
                    pieces = specimen.split('-')
                    SiteRec[expedition_col] = pieces[0]
                    location = pieces[1]
                SiteRec[loc_name_col] = locname
                AniRec[citation_col] = "This study"
                SpecRec[citation_col] = "This study"
                SampRec[citation_col] = "This study"
                SiteRec[citation_col] = "This study"
            AniRec[citation_col] = "This study"
            AniRec[instrument_col] = instrument
            AniRec[method_col] = "LP-X:AE-H:LP-AN-MS"
            AniRec[experiment_col] = specimen + "_" + "LP-AN-MS"
            AniRec[analyst_col] = user
            for key in list(AniRec.keys()):
                MeasRec[key] = AniRec[key]
            MeasRec['experiment'] = AniRec.get('experiments', '')
            if 'experiments' in MeasRec:
                MeasRec.pop('experiments')
            MeasRec[quality_col] = 'g'
            AniRec[aniso_quality_col] = 'g'
            MeasRec[meas_standard_col] = 'u'
            MeasRec[meas_description_col] = 'Bulk susceptibility measurement'
            AniRec[aniso_type_col] = "AMS"
            AniRec[aniso_unit_col] = "Normalized by trace"
            if spin == 1:
                AniRec[aniso_n_col] = "192"
            else:
                AniRec[aniso_n_col] = "15"
        if 'Azi' in words and isspec == '0':
            # AGICO orientation parameters (O.P.), as in the Remasoft manual:
            # P1 clock position of the fiducial mark (specimen X axis), P2 0 if
            # Dip is the dip of the frontal side, 90 if it is the plunge of the
            # core axis, P3 clock position of the direction whose azimuth (Azi)
            # was measured, P4 0 if the bedding is given as dip direction/dip,
            # 90 if as strike (right-hand rule)/dip
            field_az = float(words[1])
            P1, P2, P3, P4 = [int(word) for word in words[4:8]]
            if P1 not in (12, 3, 6, 9) or P3 not in (12, 3, 6, 9) or P2 not in (0, 90) or P4 not in (0, 90):
                message = '{}: orientation parameters (O.P.) {} {} {} {} are not supported'.format(
                    specimen, P1, P2, P3, P4)
                print('-E- ' + message)
                return False, message
        if 'Dip' in words:
            # convert actual volume to m^3 from cm^3
            SpecRec[spec_volume_col] = '%8.3e' % (float(words[10]) * 1e-6)
            field_dip = float(words[1])
            if or_con:
                # the orientation convention given replaces P1-P3: Azi and Dip
                # are read as mag_azimuth and field_dip of that convention
                lab_orientation = pmag.orient(field_az, field_dip, or_con)
                if lab_orientation is None:
                    message = 'orientation convention {} is not supported'.format(or_con)
                    print('-E- ' + message)
                    return False, message
                labaz, labdip = lab_orientation[0] % 360., lab_orientation[1]
            else:
                # azimuth and dip of the 12 o'clock line of the frontal side
                labaz, labdip = _agico_orientation(field_az, field_dip, P2, P3)
                if P1 == 6:
                    # the X axis is the opposite line
                    labaz, labdip = (labaz + 180.) % 360., -labdip
                elif P1 in (3, 9):
                    # rotate the specimen tensor from the fiducial mark to the 12 o'clock line
                    rotation = 30. * P1
            labdip = labdip + 0.  # no -0.0
            SampRec[azimuth_col] = str(round(labaz, 1))
            SampRec[samp_dip_col] = str(round(labdip, 1))
        if 'T1' in words and 'F1' in words:
            k += 2  # read in fourth line down
            line = Data[k]
            rec = line.split()
            dd = rec[1].split('/')
            dip_direction = float(dd[0]) % 360.
            if P4 == 90:  # strike, right-hand rule
                dip_direction = (dip_direction + 90.) % 360.
            SampRec[bed_dip_direction_col] = '%i' % (dip_direction)
            SampRec[bed_dip_col] = dd[1]
            bed_dip = float(dd[1])
        if "Mean" in words:
            # SUFAR: field, mean susceptibility, error; SAFYR and Safyr: field,
            # frequency (F1, F2, F3), mean, error; SUSAR: mean, norming factor, error
            susar = words[0] == 'Mean'
            k += 4  # read in fourth line down
            line = Data[k]
            rec = line.split()
            if susar:
                mean, err = rec[0], rec[2]
            elif rec[1].startswith('F'):
                mean, err = rec[2], rec[3]
            else:
                mean, err = rec[1], rec[2]
            MeasRec[chi_vol_col] = mean
            sigma = .01 * float(err) / 3.
            AniRec[aniso_sigma_col] = '%.3e' % (sigma)
        if "factors" in words:
            k += 4  # read in second line down
            line = Data[k]
            rec = line.split()
        if "Specimen" in words:  # first part of specimen data
            # eigenvalues sum to unity - not 3
            s1_val = '%9.6f' % (float(words[5]) / 3.)
            s2_val = '%9.6f' % (float(words[6]) / 3.)
            s3_val = '%9.6f' % (float(words[7]) / 3.)
            k += 1
            line = Data[k]
            rec = line.split()
            # eigenvalues sum to unity - not 3
            s4_val= '%9.6f' % (float(rec[5]) / 3.)
            s5_val = '%9.6f' % (float(rec[6]) / 3.)
            s6_val = '%9.6f' % (float(rec[7]) / 3.)
            vals = (s1_val, s2_val, s3_val, s4_val, s5_val, s6_val)
            if rotation:
                rotated = _rotate_s([float(v) for v in vals], rotation)
                vals = tuple('%9.6f' % v for v in rotated)
                AniRec[aniso_description_col] = ("tensor rotated by {:.0f} degrees about the specimen z axis, "
                                                 "from the fiducial mark to the 12 o'clock line (AGICO P1 = {})").format(rotation, P1)
            # AGICO norms a tensor by the mean of its absolute principal susceptibilities: the trace
            # of a diamagnetic one is -1, its largest axis the least negative (Ax1); a tensor whose
            # principal values have both signs is written in SI
            sign, tensor, unit, note = _ams_tensor_sign(vals, MeasRec.get(chi_vol_col))
            s_format = '%12.10f'
            if unit == 'SI':
                scale = abs(sum(tensor[:3]) / sum(float(v) for v in vals[:3]))
                vals, s_format = tuple('%.6e' % v for v in tensor), '%.6e'
                AniRec[aniso_unit_col] = unit
                AniRec[aniso_sigma_col] = '%.3e' % (float(AniRec[aniso_sigma_col]) * scale)
            AniRec['aniso_s'] = ":".join([v.strip() for v in vals])
            if note:
                AniRec[aniso_description_col] = "; ".join(
                    x for x in (AniRec.get(aniso_description_col, ''), note) if x)
                print("-W- {}: {}".format(specimen, note))
            #
            AniRec[aniso_tilt_corr_col] = '-1'
            AniRecs.append(AniRec)
            AniRecG, AniRecT = {}, {}
            for key in list(AniRec.keys()):
                AniRecG[key] = AniRec[key]
            for key in list(AniRec.keys()):
                AniRecT[key] = AniRec[key]
            # the rotation note is about the specimen coordinates only
            if note:
                AniRecG[aniso_description_col] = AniRecT[aniso_description_col] = note
            else:
                AniRecG.pop(aniso_description_col, None)
                AniRecT.pop(aniso_description_col, None)
            sbar = [float(v) for v in vals]
            sbarg = pmag.dosgeo(sbar, labaz, labdip)
            vals = tuple(s_format % v for v in sbarg)
            AniRecG['aniso_s'] = ":".join([v.strip() for v in vals])
            AniRecG[aniso_tilt_corr_col] = '0'
            AniRecs.append(AniRecG)
            if bed_dip != "" and bed_dip != 0:  # have tilt correction
                sbart = pmag.dostilt(sbarg, dip_direction, bed_dip)
                vals = tuple(s_format % v for v in sbart)
                AniRecT["aniso_s"] = ":".join([v.strip() for v in vals])
                AniRecT[aniso_tilt_corr_col] = '100'
                AniRecs.append(AniRecT)
            for key in ['site','sample']:
                if key in MeasRec.keys():del MeasRec[key]
            for key in ['site']:
                if key in SpecRec.keys():del SpecRec[key]
            for key in ['sample']:
                if key in SiteRec.keys():del SiteRec[key]
            MeasRecs.append(MeasRec)
            if SpecRec[spec_name_col] not in specnames:
                SpecRecs.append(SpecRec)
                specnames.append(SpecRec[spec_name_col])
            if SampRec[samp_name_col] not in sampnames:
                SampRecs.append(SampRec)
                sampnames.append(SampRec[samp_name_col])
            if SiteRec[site_name_col] not in sitenames:
                SiteRecs.append(SiteRec)
                sitenames.append(SiteRec[site_name_col])
        k += 1  # skip to next specimen

    pmag.magic_write(meas_output, MeasRecs, meas_table_name)
    print("bulk measurements put in ", meas_output)
    # if isspec=="0":
    SpecOut, keys = pmag.fillkeys(SpecRecs)
    #
    full_SpecOut = []
    spec_list = []
    for rec in SpecOut:
        full_SpecOut.append(rec)
        spec_name = rec[spec_name_col]
        if spec_name not in spec_list:
            spec_list.append(spec_name)
            ani_recs = pmag.get_dictitem(AniRecs, spec_name_col, spec_name, 'T')
            full_SpecOut.extend(ani_recs)

        # FILL KEYS
            full_SpecOut, keys = pmag.fillkeys(full_SpecOut)
        else:
            full_SpecOut = SpecOut
    _fill_required_codes(full_SpecOut, SampRecs, MeasRecs)
    pmag.magic_write(spec_outfile, full_SpecOut, spec_table_name)
    print("specimen/anisotropy info put in ", spec_outfile)
    SampOut, keys = pmag.fillkeys(SampRecs)
    pmag.magic_write(samp_outfile, SampOut, samp_table_name)
    print("sample info put in ", samp_outfile)
    SiteOut, keys = pmag.fillkeys(SiteRecs)
    pmag.magic_write(site_outfile, SiteOut, site_table_name)
    print("site info put in ", site_outfile)
    return True, meas_output


def _is_number(text):
    """True if text reads as a number (e.g. "4.116564E-02")."""
    try:
        float(text)
        return True
    except ValueError:
        return False


def tdt(input_dir_path, experiment_name="Thellier", meas_file_name="measurements.txt",
        spec_file_name="specimens.txt", samp_file_name="samples.txt",
        site_file_name="sites.txt", loc_file_name="locations.txt",
        user="", location="", lab_dec=None, lab_inc=None, moment_units="mA/m",spec_name_con=1,
        samp_name_con="sample=specimen", samp_name_chars=0,
        site_name_con="site=sample", site_name_chars=0, volume=12.,
        output_dir_path="",verbose=False):

    """
    converts TDT formatted files to measurements format files

    Parameters
    ----------
    input_dir_path : str
        directory with one or more .tdt files
    experiment_name : str
        one of: ["Thellier", "ATRM 6 positions"] ("ATRM 6 pos" for short), default "Thellier"
    meas_file_name : str
        default "measurements.txt"
    spec_file_name : str
        default "specimens.txt"
    samp_file_name : str
        default "samples.txt"
    site_file_name : str
        default "sites.txt"
    loc_file_name : str
        default "locations.txt"
    user : str
        default ""
    location : str
        default ""
    lab_dec, lab_inc : float
        direction of the lab field of a Thellier experiment in specimen
        coordinates (90 inclination: along +z). The files do not record it:
        when not given it is inferred from the data (the mean direction of
        the pTRMs gained at the in-field steps, the nearest coordinate axis
        when within 15 degrees of it), with a warning; when it cannot be,
        0, 90 (+z, ThellierTool's assumption) is written
    moment_units : str
        must be one of: ["mA/m", "A/m", "emu", "Am^2"], default "mA/m".
        "mA/m" is converted to a moment (magn_moment) with the volume; "A/m" is
        written as a magnetization (magn_volume), unchanged, and needs no volume
    spec_name_con : int or str
        1 : specimen=spec_name, where "spec_name" is the first column in the file
        2 : specimen=filename, where filename is the name of the file without the extension '.tdt' of 'TDT'
        default = 1 ("1" and "2" are read as 1 and 2)
    samp_name_con : str or int
        {1: "sample=specimen", 2: "no. of terminate characters", 3: "character delimited"}
    samp_name_chars : str or int
        number of characters to remove for sample name, (or delimiting character), default 0
    site_name_con : str or int
        {1: "site=sample", 2: "no. of terminate characters", 3: "character delimited"}
    site_name_chars : str or int
        number of characters to remove for site name, (or delimiting character), default 0
    volume : float
        volume in cc, default 12
    output_dir_path : str
        path for file output, defaults to input_dir_path


    Returns
    ---------
    tuple : (True if program ran else False, measurement outfile name or error message if failed)
    """

    # --------------------------------------
    # Read the files
    #
    # Database structure
    # Thellier_type experiment:
    #
    # 1) Each file contains the data one specimen
    # 2) First line is the header: "Thellier-tdt"
    # 3) Second line in header inlucdes 4 fields:
    #    [Blab] ,[unknown_1] , [unknown_2] , [unknown_3] , [unknown_4]
    # 4) Body includes 5 fields
    #    [specimen_name], [treatments], [moment],[meas_dec],[meas_dec
    # Tretment: XXX.0 (zerofield)
    #           XXX.1 (infield)
    #           XXX.2 (pTRM check)
    #           XXX.3 (Tail check)
    #           XXX.4 (Additivity check; Krasa et al., 2003)
    #           XXX.5 (Original Thellier-Thellier protocol. )
    #                 (where .5 is for the second direction and .1 in the first)
    # XXX = temperature in degrees
    #
    #
    # IMPORTANT ASSUMPTION:
    # (1) lab field is always in Z direction (theta=0, phi=90)
    # (2) Thermal demagnetization - NO MICROWAVE
    # (3) if if XXX <50 then assuming that this is NRM (273K)
    #
    # -------------------------------------
    #
    #   ATRM in six positions
    #
    # Treatment: XXX.0 zerofield
    #           XXX.1 +x
    #           XXX.2 +y
    #           XXX.3 +z
    #           XXX.4 -x
    #           XXX.5 -y
    #           XXX.6 -z
    #           XXX.7 alteration check
    #   IMPORTANT REMARKS:
    #
    # (1) If the program check if the direction of the magnetization fits the coding above
    # if not, an error message will appear
    # (2) Alteration ckeck can be in any direction
    # (3) the order of the measurements is not important
    #


    def magnitude(value, experiment):
        """The moment or magnetization of a data row, in the MagIC column of its unit, with the
        precision of the file (12 significant digits): the pTRM checks are small differences of
        these vectors."""
        units = experiment['moment_units']
        if units == 'mA/m':  # converted to Am^2 with the volume
            return {"magn_moment": "%.12g" % (float(value) * 1e-3 * float(experiment['volume']))}
        if units == 'emu':
            return {"magn_moment": "%.12g" % (float(value) * 1e-3)}  # converted to Am^2
        if units == 'Am^2':
            return {"magn_moment": "%.12g" % (float(value))}
        if units == 'A/m':  # a magnetization: the volume of the specimen is not needed
            return {"magn_volume": "%.12g" % (float(value))}
        raise ValueError("moment_units must be one of mA/m, A/m, emu, Am^2, not {!r}".format(units))

    def get_sample_name(specimen, sample_naming_convention):
        if sample_naming_convention[0] == "sample=specimen":
            sample = specimen
        elif sample_naming_convention[0] == "no. of terminate characters":
            n = int(sample_naming_convention[1])*-1
            sample = specimen[:n]
        elif sample_naming_convention[0] == "character delimited":
            d = sample_naming_convention[1]
            sample_splitted = specimen.split(d)
            if len(sample_splitted) == 1:
                sample = sample_splitted[0]
            else:
                sample = d.join(sample_splitted[:-1])
        return sample

    def get_site_name(sample, site_naming_convention):
        if site_naming_convention[0] == "site=sample":
            site = sample
        elif site_naming_convention[0] == "no. of terminate characters":
            n = int(site_naming_convention[1])*-1
            site = sample[:n]
        elif site_naming_convention[0] == "character delimited":
            d = site_naming_convention[1]
            site_splitted = sample.split(d)
            if len(site_splitted) == 1:
                site = site_splitted[0]
            else:
                site = d.join(site_splitted[:-1])
        return site

    ## format some variables

    if experiment_name == "ATRM 6 pos":
        experiment_name = "ATRM 6 positions"
    if experiment_name not in ("Thellier", "ATRM 6 positions"):
        message = "experiment_name must be Thellier or ATRM 6 positions, not {!r}".format(experiment_name)
        print(message)
        return False, message
    if moment_units not in ("mA/m", "A/m", "emu", "Am^2"):
        message = "moment_units must be one of mA/m, A/m, emu, Am^2, not {!r}".format(moment_units)
        print(message)
        return False, message
    # convert volume from cc to m^3
    volume = float(volume) * 1e-6
    if not output_dir_path:
        output_dir_path = input_dir_path
    samp_name_cons = {1: 'sample=specimen', 2: 'no. of terminate characters', 3: 'character delimited'}
    if not samp_name_con:
        samp_name_con = "sample=specimen"
    elif samp_name_con not in samp_name_cons.values():
        try:
            samp_name_con =  samp_name_cons.get(int(samp_name_con), 'sample=specimen')
        except ValueError:
            samp_name_con="sample=specimen"
    if samp_name_con == 'no. of terminate characters' and not samp_name_chars:
        print("-W- You have selected the sample naming convention: 'no. of terminate characters',\n    but have provided the number of characters as 0.\n    Defaulting to use 'sample=specimen' instead.")
        samp_name_con = 'sample=specimen'
    elif samp_name_con == 'character delimited' and not samp_name_chars:
        print("-W- The sample naming convention 'character delimited' needs a delimiter; 'sample=specimen' is used instead.")
        samp_name_con = 'sample=specimen'

    site_name_cons =  {1: 'site=sample', 2: 'no. of terminate characters', 3: 'character delimited'}
    if not site_name_con:
        site_name_con = "site=sample"
    elif site_name_con not in site_name_cons.values():
        try:
            site_name_con = site_name_cons.get(int(site_name_con), 'site=sample')
        except ValueError:
            site_name_con = "site=sample"
    if site_name_con == 'no. of terminate characters' and not site_name_chars:
        print("-W- You have selected the site naming convention: 'no. of terminate characters',\n    but have provided the number of characters as 0.\n    Defaulting to use 'site=sample' instead.")
        site_name_con = 'site=sample'
    elif site_name_con == 'character delimited' and not site_name_chars:
        print("-W- The site naming convention 'character delimited' needs a delimiter; 'site=sample' is used instead.")
        site_name_con = 'site=sample'

    # not given: written as nan and inferred from the data
    infer_direction = lab_dec in (None, "") or lab_inc in (None, "")
    if infer_direction:
        lab_dec, lab_inc = 'nan', 'nan'
    try:
        spec_name_con = int(spec_name_con)
    except (TypeError, ValueError):
        message = "spec_name_con must be 1 (the first column) or 2 (the file name), not {!r}".format(spec_name_con)
        print(message)
        return False, message

    Data = {}
    # files that could not be read, with the reason; the others are converted
    skipped_files = []

    # -----------------------------------
    # First, read all files and sort data by specimen and by Experiment type
    # -----------------------------------

    # the files in name order, so that the output does not depend on the order of the directory;
    # the extension is .tdt or .TDT
    for files in sorted(os.listdir(input_dir_path)):
        if files.lower().endswith(".tdt"):
            fname = os.path.join(input_dir_path, files)
            if verbose:print("Open file: ", fname)
            fin = open(fname, 'r')
            header_codes = ['labfield', 'core_azimuth',
                            'core_plunge', 'bedding_dip_direction', 'bedding_dip']
            body_codes = ['specimen_name',
                          'treatment', 'moment', 'dec', 'inc']
            tmp_body = []
            tmp_header_data = {}
            line_number = 0
            continue_reading = True
            file_error = ""
            lines = fin.readlines()
            fin.close()
            # skip empty lines at the top of the file, then ignore the first line (the title)
            while lines and lines[0].strip() == "":
                lines = lines[1:]
            lines = lines[1:]
            for line in lines:

                if "END" in line:
                    break

                # an empty line, or one of tabs or spaces as exported from a
                # spreadsheet, is skipped: it must not end the file in the middle
                # of the data
                if line.strip() == "":
                    continue

                # fields are separated by tabs, and a specimen name can hold a space
                # (e.g. "45. GTX02061"); a file without tabs is split on spaces
                if '\t' in line:
                    this_line = [field.strip() for field in line.strip('\r\n').split('\t') if field.strip()]
                    # a data row whose fields are separated partly by spaces (e.g. a space between
                    # name and step, or a stray tab at the end of a space-separated row) is split on
                    # whitespace, as a file without tabs is
                    if line_number != 0 and len(this_line) < 5 and len(line.split()) >= 5:
                        this_line = line.strip('\n').split()
                    # a step, moment or direction field with a space in it holds two values (e.g. a
                    # moment written "4.116564E-02 1"); splitting it on the space would shift the
                    # declination and inclination by one column, so the file is not converted. A
                    # field that does not start with a number (a row of column names) is left to
                    # the check of the data rows below.
                    elif line_number != 0 and len(this_line) >= 5:
                        for column, field in zip(('treatment', 'moment', 'declination', 'inclination'),
                                                 this_line[1:5]):
                            if len(field.split()) > 1 and _is_number(field.split()[0]):
                                file_error = ('{}: the {} field of this data row holds more than one value ({!r}), '
                                              'so its values cannot be told apart: {}').format(
                                                  files, column, field, line.strip())
                                break
                        if file_error:
                            break
                else:
                    this_line = line.strip('\n').split()

                # the header line can have empty fields (e.g. 40, two tabs, 0 0 0),
                # so it is the first line after the title however many fields it has
                # a row of fewer than five fields is not a measurement: one with the specimen name
                # only (as in some ThellierTool 4 files) is left out, any other with a warning (e.g.
                # numbers written together, "0.9-12.3")
                if len(this_line) < 5 and line_number != 0:
                    if len(this_line) > 1:
                        print("-W- {}: a row of fewer than five fields is left out: {}".format(
                            files, line.strip()))
                    continue

                # -------------------------------
                # Read information from Header and body
                # The data is stored in a dictionary:
                # Data[specimen][Experiment_Type]['header_data']=tmp_header_data  --> a dictionary with header data
                # Data[specimen][Experiment_Type]['meas_data']=[dict1, dict2, ...] --> a list of dictionaries with measurement data
                # -------------------------------

                # ---------------------------------------------------
                # header
                # ---------------------------------------------------
                if line_number == 0:

                    # the header fields are separated by tabs and can be empty
                    # (40, two tabs, 0 0 0): split on the tabs so that each value
                    # stays under its own name
                    if '\t' in line:
                        fields = [field.strip() for field in line.rstrip('\r\n').split('\t')]
                    else:
                        fields = this_line
                    for i in range(min(len(fields), len(header_codes))):
                        tmp_header_data[header_codes[i]] = fields[i]
                    try:
                        float(tmp_header_data['labfield'])
                    except (KeyError, ValueError):
                        file_error = "{}: the line after the title should start with the lab field in microtesla, found: {}".format(
                            files, line.strip())
                        break

                    line_number += 1

                # ---------------------------------------------------
                # body
                # ---------------------------------------------------

                else:
                    tmp_data = {}
                    for i in range(min(len(this_line), len(body_codes))):
                        tmp_data[body_codes[i]] = this_line[i]
                    # the first step labelled NRM is the step 0.00
                    if not tmp_body and tmp_data.get('treatment', '').upper() == 'NRM':
                        tmp_data['treatment'] = '0.00'
                    # the step is a ThellierTool treatment code (e.g. 125.00, 125.11);
                    # a label such as NRM or 125C stops the conversion with a message
                    try:
                        for key in ('treatment', 'moment', 'dec', 'inc'):
                            float(tmp_data[key])
                    except (KeyError, ValueError):
                        file_error = ("{}: data row not understood; the step should be a ThellierTool "
                                      "treatment code such as 125.00 or 125.11, and the moment, declination "
                                      "and inclination numbers: {}").format(files, line.strip())
                        if re.match(r'^\d+(\.\d*)?\s*C$', tmp_data.get('treatment', ''), re.IGNORECASE):
                            file_error += (" (a step labelled with a temperature and C, as a measurement session "
                                           "labels its steps, does not say whether it is a zero-field, in-field or "
                                           "check step)")
                        break
                    tmp_body.append(tmp_data)

                    # ------------

                    if spec_name_con==1:
                        specimen = tmp_body[0]['specimen_name']
                    else:
                        # the file name without its extension
                        specimen = os.path.splitext(os.path.basename(fname))[0]
                    line_number += 1

            if not file_error and not tmp_body:
                file_error = "{}: no data rows (a specimen name, a step, the moment, declination and inclination)".format(files)
            if file_error:
                print("-W- " + file_error + "; the file is left out")
                skipped_files.append(file_error)
                continue
            if specimen not in list(Data.keys()):
                Data[specimen] = {}
            Experiment_Type = experiment_name
            if Experiment_Type not in list(Data[specimen].keys()):
                Data[specimen][Experiment_Type] = {}
            else:
                print("-W- {}: specimen {} is also in an earlier file, whose measurements are replaced by "
                      "these".format(files, specimen))
            Data[specimen][Experiment_Type]['meas_data'] = tmp_body
            Data[specimen][Experiment_Type]['header_data'] = tmp_header_data
            Data[specimen][Experiment_Type]['sample_naming_convention'] = [samp_name_con, samp_name_chars]
            Data[specimen][Experiment_Type]['site_naming_convention'] = [site_name_con, site_name_chars]
            Data[specimen][Experiment_Type]['location'] = location
            Data[specimen][Experiment_Type]['user_name'] = user
            Data[specimen][Experiment_Type]['volume'] = volume
            Data[specimen][Experiment_Type]['moment_units'] = moment_units
            Data[specimen][Experiment_Type]['labfield_DI'] = [lab_dec, lab_inc]

    if not Data:
        if skipped_files:
            message = "No .tdt file could be read: " + "; ".join(skipped_files)
        else:
            message = "No .tdt files in " + str(input_dir_path)
        print(message)
        return False, message
    if skipped_files:
        print("-W- {} of the .tdt files were left out (see the warnings above)".format(len(skipped_files)))

    # -----------------------------------
    # Convert Data{} to MagIC
    # -----------------------------------
    MeasRecs, SpecRecs, SampRecs, SiteRecs, LocRecs = [], [], [], [], []
    specimens_list = list(Data.keys())
    specimens_list.sort()
    for specimen in specimens_list:
        Experiment_Types_list = list(Data[specimen].keys())
        Experiment_Types_list.sort()
        for Experiment_Type in Experiment_Types_list:
            if Experiment_Type in ["Thellier"]:

                tmp_MeasRecs = []


                header_line = Data[specimen][Experiment_Type]['header_data']
                experiment_treatments = []
                measurement_running_number = 0
                # start to make a list of the methcodes. and later will merge it to one string
                methcodes = ["LP-PI-TRM"]

                for i in range(len(Data[specimen][Experiment_Type]['meas_data'])):
                    meas_line = Data[specimen][Experiment_Type]['meas_data'][i]

                    # ------------------
                    # check if the same treatment appears more than once. If yes, assuming that the measurements is repeated twice,
                    # ignore the first, and take only the second one
                    # ------------------

                    if i < (len(Data[specimen][Experiment_Type]['meas_data'])-2):
                        Repeating_measurements = True
                        for key in ['treatment', 'specimen_name']:
                            if Data[specimen][Experiment_Type]['meas_data'][i][key] != Data[specimen][Experiment_Type]['meas_data'][i+1][key]:
                                Repeating_measurements = False
                        if Repeating_measurements == True:
                            print("-W- specimen {}: step {} is measured twice; the first measurement is left out".format(
                                specimen, Data[specimen][Experiment_Type]['meas_data'][i]['treatment']))
                            continue
                    # ------------------
                    # Special treatment for first line (NRM data).
                    # ------------------

                    if i == 0:
                        if "." not in meas_line['treatment']:
                            if float(meas_line['treatment']) < 50:
                                meas_line['treatment'] = "0.0"
                        # if NRM is in the form of ".0" instead of "0.0"
                        elif meas_line['treatment'].split(".")[0] == "" and meas_line['treatment'].split(".")[1] == '0':
                            meas_line['treatment'] = "0.0"
                        # if NRM is in the form of "20.0" instead of "0.0"
                        elif float(meas_line['treatment'].split(".")[0]) < 50 and float(meas_line['treatment'].split(".")[-1]) == 0:
                            meas_line['treatment'] = "0.0"

                    # ------------------
                    # fix line in format of XX instead of XX.YY
                    # ------------------
                    if "." not in meas_line['treatment']:
                        meas_line['treatment'] = meas_line['treatment']+".0"
                    # the step code without the zeros after it: 1, 10 and 100 are in field, 12 and 120 a pTRM check
                    temperature, code = meas_line['treatment'].split(".")
                    meas_line['treatment'] = temperature + "." + (code.rstrip("0") or "0")

                    # ------------------
                    # init names and dictionaries
                    # ------------------

                    MeasRec, SpecRec, SampRec, SiteRec, LocRec = {}, {}, {}, {}, {}

                    # convert from microT to Tesla
                    labfield = float(header_line['labfield'])*1e-6
                    sample = get_sample_name(
                        specimen, Data[specimen][Experiment_Type]['sample_naming_convention'])
                    site = get_site_name(
                        sample, Data[specimen][Experiment_Type]['site_naming_convention'])
                    location = Data[specimen][Experiment_Type]['location']
                    if location == '':
                        location = 'unknown'

                    # ------------------
                    # Fill data
                    # ------------------

                    # Start with S'tables and Loc Table
                    if specimen != "" and specimen not in [x['specimen'] if 'specimen' in list(x.keys()) else "" for x in SpecRecs]:
                        SpecRec['specimen'] = specimen
                        SpecRec['sample'] = sample
                        if Data[specimen][Experiment_Type]['moment_units'] != 'A/m':
                            # the volume given (default 12 cc), with which mA/m is converted
                            SpecRec['volume'] = Data[specimen][Experiment_Type]['volume']
                        SpecRec['citations'] = "This study"
                        SpecRec['analysts'] = Data[specimen][Experiment_Type]['user_name']
                        SpecRecs.append(SpecRec)
                    if sample != "" and sample not in [x['sample'] if 'sample' in list(x.keys()) else "" for x in SampRecs]:
                        SampRec['sample'] = sample
                        SampRec['site'] = site
                        SampRec['citations'] = "This study"
                        SampRec['analysts'] = Data[specimen][Experiment_Type]['user_name']
                        SampRecs.append(SampRec)
                    if site != "" and site not in [x['site'] if 'site' in list(x.keys()) else "" for x in SiteRecs]:
                        SiteRec['site'] = site
                        SiteRec['location'] = location
                        SiteRec['citations'] = "This study"
                        SiteRec['analysts'] = Data[specimen][Experiment_Type]['user_name']
                        SiteRecs.append(SiteRec)
                    if location != "" and location not in [x['location'] if 'location' in list(x.keys()) else "" for x in LocRecs]:
                        LocRec['location'] = location
                        LocRec['citations'] = "This study"
                        LocRec['analysts'] = Data[specimen][Experiment_Type]['user_name']
                        LocRecs.append(LocRec)

                    # now the measurement Rec
                    MeasRec['citations'] = "This study"
                    # experiment is set in pmag.measurements_methods3
                    # MeasRec["experiments"]=""
                    MeasRec["specimen"] = specimen
                    MeasRec['analysts'] = Data[specimen][Experiment_Type]['user_name']
                    MeasRec["quality"] = 'g'
                    MeasRec["standard"] = 'u'
                    MeasRec["treat_step_num"] = "%i" % measurement_running_number
                    MeasRec["dir_dec"] = meas_line['dec']
                    MeasRec["dir_inc"] = meas_line['inc']
                    MeasRec.update(magnitude(meas_line['moment'], Data[specimen][Experiment_Type]))
                    MeasRec["meas_temp"] = '273.'  # room temp in kelvin

                    # Date and time
##                                    date=meas_line['Measurement Date'].strip("\"").split('-')
# yyyy=date[2];dd=date[1];mm=date[0]
##                                    hour=meas_line['Measurement Time'].strip("\"")
# MeasRec["measurement_date"]=yyyy+':'+mm+":"+dd+":"+hour

                    # lab field data: distinguish between PI experiments to AF/Thermal
                    treatments = meas_line['treatment'].split(".")
                    if float(treatments[1]) == 0:
                        MeasRec["treat_dc_field"] = '0'
                        MeasRec["treat_dc_field_phi"] = '0'
                        MeasRec["treat_dc_field_theta"] = '0'
                    else:
                        MeasRec["treat_dc_field"] = '%8.3e' % (labfield)
                        # nan when not given: inferred from the data below
                        MeasRec["treat_dc_field_phi"] = Data[specimen][Experiment_Type]['labfield_DI'][0]
                        MeasRec["treat_dc_field_theta"] = Data[specimen][Experiment_Type]['labfield_DI'][1]

                    # ------------------
                    # Lab Treatments
                    # ------------------

                    # NRM
                    if float(treatments[0]) == 0 and float(treatments[1]) == 0:
                        MeasRec["method_codes"] = "LT-NO"
                        experiment_treatments.append('0')
                        MeasRec["treat_temp"] = '273.'
                        IZorZI = ""

                    # Zerofield step
                    elif float(treatments[1]) == 0:
                        MeasRec["method_codes"] = "LT-T-Z"
                        MeasRec["treat_temp"] = '%8.3e' % (
                            float(treatments[0])+273.)  # temp in kelvin

                        #  check if this is ZI or IZ:
                        for j in range(0, i):
                            previous_lines = Data[specimen][Experiment_Type]['meas_data'][j]
                            if previous_lines['treatment'].split(".")[0] == meas_line['treatment'].split(".")[0]:
                                if float(previous_lines['treatment'].split(".")[1]) == 1 or float(previous_lines['treatment'].split(".")[1]) == 10:
                                    if "LP-PI-TRM-IZ" not in methcodes:
                                        methcodes.append("LP-PI-TRM-IZ")
                                    IZorZI = ""
                                else:
                                    IZorZI = "Z"

                    # Infield step
                    elif float(treatments[1]) == 1 or float(treatments[1]) == 10 or float(treatments[1]) == 11:
                        MeasRec["method_codes"] = "LT-T-I"
                        MeasRec["treat_temp"] = '%8.3e' % (
                            float(treatments[0])+273.)  # temp in kelvin

                        # check if this is ZI,IZ:
                        for j in range(0, i):
                            previous_lines = Data[specimen][Experiment_Type]['meas_data'][j]
                            if previous_lines['treatment'].split(".")[0] == meas_line['treatment'].split(".")[0]:
                                if float(previous_lines['treatment'].split(".")[1]) == 0:
                                    if "LP-PI-TRM-ZI" not in methcodes:
                                        methcodes.append("LP-PI-TRM-ZI")
                                        IZorZI = ""
                                else:
                                    IZorZI = "I"
                    # pTRM check step
                    elif float(treatments[1]) == 2 or float(treatments[1]) == 20 or float(treatments[1]) == 12:
                        MeasRec["method_codes"] = "LT-PTRM-I"
                        MeasRec["treat_temp"] = '%8.3e' % (
                            float(treatments[0])+273.)  # temp in kelvin
                        if "LP-PI-ALT" not in methcodes:
                            methcodes.append("LP-PI-ALT")

                    # Tail check step
                    elif float(treatments[1]) == 3 or float(treatments[1]) == 30 or float(treatments[1]) == 13:
                        MeasRec["method_codes"] = "LT-PTRM-MD"
                        MeasRec["treat_dc_field"] = "0"
                        MeasRec["treat_dc_field_phi"] = "0"
                        MeasRec["treat_dc_field_theta"] = "0"
                        MeasRec["treat_temp"] = '%8.3e' % (
                            float(treatments[0])+273.)  # temp in kelvin
                        if "LP-PI-BT-MD" not in methcodes:
                            methcodes.append("LP-PI-BT-MD")
                            MeasRec["treat_dc_field"] = "0"
                            MeasRec["treat_dc_field_phi"] = "0"
                            MeasRec["treat_dc_field_theta"] = "0"

                    # Additivity check step
                    elif float(treatments[1]) == 4 or float(treatments[1]) == 40 or float(treatments[1]) == 14:
                        MeasRec["method_codes"] = "LT-PTRM-AC"
                        # demagnetization at a lower temperature after the in-field step (Krasa et al., 2003)
                        MeasRec["treat_dc_field"] = "0"
                        MeasRec["treat_dc_field_phi"] = "0"
                        MeasRec["treat_dc_field_theta"] = "0"
                        MeasRec["treat_temp"] = '%8.3e' % (
                            float(treatments[0])+273.)  # temp in kelvin
                        if "LP-PI-BT" not in methcodes:
                            methcodes.append("LP-PI-BT")

                    # Thellier Thellier protocol (1 for one direction and 5 for the antiparallel)
                    # Lab field direction of 1 is as put in the GUI dialog box
                    # Lab field direction of 5 is the anti-parallel direction of 1

                    elif float(treatments[1]) == 5 or float(treatments[1]) == 50:
                        MeasRec["method_codes"] = "LT-T-I"
                        MeasRec["treat_temp"] = '%8.3e' % (
                            float(treatments[0])+273.)  # temp in kelvin
                        if infer_direction:
                            # the field antiparallel to that of the .1 step, inferred with it
                            MeasRec['_lab_field_sense'] = -1
                        else:
                            MeasRec["treat_dc_field_phi"] = "%.2f" % (
                                (float(Data[specimen][Experiment_Type]['labfield_DI'][0])+180.) % 360.)
                            MeasRec["treat_dc_field_theta"] = "%.2f" % (
                                float(Data[specimen][Experiment_Type]['labfield_DI'][1])*-1.)
                        if "LP-PI-II" not in methcodes:
                            methcodes.append("LP-PI-II")

                    else:
                        message = ("specimen {}: the step {} has an unknown code after the decimal point (0 zero field, "
                                   "1 or 11 in field, 2 or 12 pTRM check, 3 or 13 tail check, 4 or 14 additivity "
                                   "check, 5 in the opposite field). For an anisotropy experiment in six positions "
                                   "use experiment_name='ATRM 6 positions'").format(specimen, meas_line['treatment'])
                        print("-E- " + message)
                        return False, message

                    # -----------------------------------

                    # MeasRec["method_codes"]=lab_treatment+":"+lab_protocols_string
                    # MeasRec["experiments"]=specimen+":"+lab_protocols_string

                    tmp_MeasRecs.append(MeasRec)
                    measurement_running_number += 1

                # arrange method_codes and experiments:
                method_codes = "LP-PI-TRM"
                # Coe mothod
                if "LP-PI-TRM-ZI" in methcodes and "LP-PI-TRM-IZ" not in methcodes and "LP-PI-II" not in methcodes:
                    method_codes = method_codes+":LP-PI-TRM-ZI"
                if "LP-PI-TRM-ZI" not in methcodes and "LP-PI-TRM-IZ" in methcodes and "LP-PI-II" not in methcodes:
                    method_codes = method_codes+":LP-PI-TRM-IZ"
                if "LP-PI-TRM-ZI" in methcodes and "LP-PI-TRM-IZ" in methcodes and "LP-PI-II" not in methcodes:
                    method_codes = method_codes+":LP-PI-BT-IZZI"
                if "LP-PI-II" in methcodes:
                    method_codes = method_codes+":LP-PI-II"
                if "LP-PI-ALT" in methcodes:
                    method_codes = method_codes+":LP-PI-ALT"
                if "LP-PI-BT-MD" in methcodes:
                    method_codes = method_codes+":LP-PI-BT-MD"
                if "LP-PI-BT" in methcodes:
                    method_codes = method_codes+":LP-PI-BT"
                for i in range(len(tmp_MeasRecs)):
                    STRING = ":".join(
                        [tmp_MeasRecs[i]["method_codes"], method_codes])
                    tmp_MeasRecs[i]["method_codes"] = STRING
                    # experiment is set in pmag.measurements_methods3
                    # STRING=":".join([tmp_MeasRecs[i]["specimen"],method_codes])
                    # tmp_MeasRecs[i]["experiments"]=STRING
                    MeasRecs.append(tmp_MeasRecs[i])

            elif Experiment_Type in ["ATRM 6 positions"]:

                tmp_MeasRecs = []

                header_line = Data[specimen][Experiment_Type]['header_data']
                experiment_treatments = []
                measurement_running_number = 0
                # start to make a list of the methcodes. and later will merge it to one string
                methcodes = ["LP-AN-TRM"]

                for i in range(len(Data[specimen][Experiment_Type]['meas_data'])):
                    meas_line = Data[specimen][Experiment_Type]['meas_data'][i]

                    # ------------------
                    # check if the same treatment appears more than once. If yes, assuming that the measurements is repeated twice,
                    # ignore the first, and take only the second one
                    # ------------------

                    if i < (len(Data[specimen][Experiment_Type]['meas_data'])-2):
                        Repeating_measurements = True
                        for key in ['treatment', 'specimen_name']:
                            if Data[specimen][Experiment_Type]['meas_data'][i][key] != Data[specimen][Experiment_Type]['meas_data'][i+1][key]:
                                Repeating_measurements = False
                        if Repeating_measurements == True:
                            print("-W- specimen {}: step {} is measured twice; the first measurement is left out".format(
                                specimen, Data[specimen][Experiment_Type]['meas_data'][i]['treatment']))
                            continue

                    # ------------------
                    # fix line in format of XX instead of XX.0
                    # ------------------
                    if "." not in meas_line['treatment']:
                        meas_line['treatment'] = meas_line['treatment']+".0"
                    if meas_line['treatment'].split(".")[1] == "":
                        meas_line['treatment'] = meas_line['treatment']+"0"

                    # ------------------
                    # init names and dictionaries
                    # ------------------

                    MeasRec, SpecRec, SampRec, SiteRec, LocRec = {}, {}, {}, {}, {}

                    # convert from microT to Tesla
                    labfield = float(header_line['labfield'])*1e-6
                    sample = get_sample_name(
                        specimen, Data[specimen][Experiment_Type]['sample_naming_convention'])
                    site = get_site_name(
                        sample, Data[specimen][Experiment_Type]['site_naming_convention'])
                    location = Data[specimen][Experiment_Type]['location']

                    # ------------------
                    # Fill data
                    # ------------------

                    # Start with S'tables and Loc Table
                    if specimen != "" and specimen not in [x['specimen'] if 'specimen' in list(x.keys()) else "" for x in SpecRecs]:
                        SpecRec['specimen'] = specimen
                        SpecRec['sample'] = sample
                        SpecRec['volume'] = Data[specimen][Experiment_Type]['volume']
                        SpecRec['citations'] = "This study"
                        SpecRec['analysts'] = Data[specimen][Experiment_Type]['user_name']
                        SpecRecs.append(SpecRec)
                    if sample != "" and sample not in [x['sample'] if 'sample' in list(x.keys()) else "" for x in SampRecs]:
                        SampRec['sample'] = sample
                        SampRec['site'] = site
                        SampRec['citations'] = "This study"
                        SampRec['analysts'] = Data[specimen][Experiment_Type]['user_name']
                        SampRecs.append(SampRec)
                    if site != "" and site not in [x['site'] if 'site' in list(x.keys()) else "" for x in SiteRecs]:
                        SiteRec['site'] = site
                        SiteRec['location'] = location
                        SiteRec['citations'] = "This study"
                        SiteRec['analysts'] = Data[specimen][Experiment_Type]['user_name']
                        SiteRecs.append(SiteRec)
                    if location != "" and location not in [x['location'] if 'location' in list(x.keys()) else "" for x in LocRecs]:
                        LocRec['location'] = location
                        LocRec['citations'] = "This study"
                        LocRec['analysts'] = Data[specimen][Experiment_Type]['user_name']
                        LocRecs.append(LocRec)

                    # Meas data now
                    MeasRec["specimen"] = specimen
                    MeasRec['analysts'] = Data[specimen][Experiment_Type]['user_name']
                    MeasRec['citations'] = "This study"
                    MeasRec["quality"] = 'g'
                    MeasRec["standard"] = 'u'
                    MeasRec["treat_step_num"] = "%i" % measurement_running_number
                    MeasRec["dir_dec"] = meas_line['dec']
                    MeasRec["dir_inc"] = meas_line['inc']
                    MeasRec.update(magnitude(meas_line['moment'], Data[specimen][Experiment_Type]))
                    MeasRec["meas_temp"] = '273.'  # room temp in kelvin

                    treatments = meas_line['treatment'].split(".")
                    if len(treatments[1]) > 1:
                        treatments[1] = treatments[1][0]

                    MeasRec["treat_temp"] = '%8.3e' % (
                        float(treatments[0])+273.)  # temp in kelvin

                    # labfield direction
                    if float(treatments[1]) == 0:
                        MeasRec["treat_dc_field"] = '0'
                        MeasRec["treat_dc_field_phi"] = '0'
                        MeasRec["treat_dc_field_theta"] = '0'
                        MeasRec["method_codes"] = "LT-T-Z:LP-AN-TRM"
                    else:

                        MeasRec["treat_dc_field"] = '%8.3e' % (labfield)

                        # alteration check as final measurement
                        if float(treatments[1]) == 7 or float(treatments[1]) == 70:
                            MeasRec["method_codes"] = "LT-PTRM-I:LP-AN-TRM"
                        else:
                            MeasRec["method_codes"] = "LT-T-I:LP-AN-TRM"

                        # find the direction of the lab field in two ways:
                        # (1) using the treatment coding (XX.1=+x, XX.2=+y, XX.3=+z, XX.4=-x, XX.5=-y, XX.6=-z)
                        # atrm declination/inlclination order
                        tdec = [0, 90, 0, 180, 270, 0, 0, 90, 0]
                        # atrm declination/inlclination order
                        tinc = [0, 0, 90, 0, 0, -90, 0, 0, 90]

                        ipos_code = int(treatments[1])-1
                        # (2) using the magnetization
                        DEC = float(MeasRec["dir_dec"])
                        INC = float(MeasRec["dir_inc"])
                        if INC < 45 and INC > -45:
                            if DEC > 315 or DEC < 45:
                                ipos_guess = 0
                            if DEC > 45 and DEC < 135:
                                ipos_guess = 1
                            if DEC > 135 and DEC < 225:
                                ipos_guess = 3
                            if DEC > 225 and DEC < 315:
                                ipos_guess = 4
                        else:
                            if INC > 45:
                                ipos_guess = 2
                            if INC < -45:
                                ipos_guess = 5
                        # prefer the guess over the code
                        ipos = ipos_guess
                        MeasRec["treat_dc_field_phi"] = '%7.1f' % (
                            tdec[ipos])
                        MeasRec["treat_dc_field_theta"] = '%7.1f' % (
                            tinc[ipos])
                        # check it
                        if ipos_guess != ipos_code and treatments[1] != '7':
                            print("-E- ERROR: check specimen %s step %s, ATRM measurements, coding does not match the direction of the lab field!" % (
                                MeasRec["specimen"], ".".join(list(treatments))))

                    MeasRecs.append(MeasRec)
                    measurement_running_number += 1

    if infer_direction:
        _fill_lab_field_direction(MeasRecs, os.path.basename(os.path.normpath(input_dir_path)),
                                  fallback=(0., 90.), fmt='%g')

    # -------------------------------------------
    #  measurements.txt
    # -------------------------------------------

    MeasOuts = pmag.measurements_methods3(MeasRecs, noave=True)
    _fill_required_codes(SpecRecs, SampRecs, MeasOuts)
    con = cb.Contribution(output_dir_path, read_tables=[])

    con.add_magic_table_from_data(dtype='specimens', data=SpecRecs)
    con.add_magic_table_from_data(dtype='samples', data=SampRecs)
    con.add_magic_table_from_data(dtype='sites', data=SiteRecs)
    con.add_magic_table_from_data(dtype='locations', data=LocRecs)
    con.add_magic_table_from_data(dtype='measurements', data=MeasOuts)
    con.write_table_to_file('specimens', spec_file_name)
    con.write_table_to_file('samples', samp_file_name)
    con.write_table_to_file('sites', site_file_name)
    con.write_table_to_file('locations', loc_file_name)
    meas_file = con.write_table_to_file('measurements', meas_file_name)
    return True, meas_file

    # -------------------------------------------


### Utrecht conversion

def _utrecht_line(data):
    """
    The next line of a Utrecht file that is not blank.

    Args:
        data (file): the Utrecht file, open for reading

    Returns:
        str: the line without white space or line ending at either end, or ''
            at the end of the file
    """
    line = data.readline()
    while line and not line.strip():
        line = data.readline()
    return line.strip()


def _utrecht_timestamp(date, time, dmy_flag=False):
    """
    The UTC timestamp of the date and the local (Utrecht) time of a
    measurement in a Utrecht file.

    Args:
        date (str): month/day/year (day/month/year with dmy_flag), with '/' or
            '-'; year-month-day, with a year of four digits, or of two digits
            and '-' (16-01-04); or with the name of the month (Oct 23 2019)
        time (str): on a 24-hour (16:09:48) or a 12-hour (4:09:48 PM) clock;
            the seconds may be left out
        dmy_flag (bool): the day comes before the month

    Returns:
        str: e.g. 2007-05-31T14:09:48Z

    Raises:
        ValueError: if the date or time cannot be read
    """
    date = ' '.join(date.strip('" ').split())
    formats = ["%Y-%m-%d", "%y-%m-%d", "%b %d %Y", "%d-%m-%Y" if dmy_flag else "%m-%d-%Y"]
    for date_format in formats:
        try:
            day = datetime.datetime.strptime(
                date if "%y" in date_format else date.replace("/", "-").replace(" - ", "-"), date_format)
            break
        except ValueError:
            continue
    else:
        raise ValueError("cannot read the date " + date)
    time = time.strip().strip('"').upper()
    am_pm = time[-2:] if time.endswith(("AM", "PM")) else ""
    clock = [int(part) for part in time[:len(time) - len(am_pm)].split(":")]
    if len(clock) < 2:
        raise ValueError("cannot read the time " + time)
    hour = clock[0] % 12 + (12 if am_pm == "PM" else 0) if am_pm else clock[0]
    naive = day.replace(hour=hour, minute=clock[1], second=clock[2] if len(clock) > 2 else 0)
    try:
        local_dt = pytz.timezone("Europe/Amsterdam").localize(naive, is_dst=None)
    except pytz.exceptions.InvalidTimeError as ex:
        raise ValueError("no single local time {} (change to or from summer time)".format(ex))
    return local_dt.astimezone(pytz.utc).strftime("%Y-%m-%dT%H:%M:%S")+"Z"


def _utrecht_timestamps(blocks, dmy_flag=False):
    """
    The timestamps of the measurements of a Utrecht file. The day and the month
    are in one order throughout the file, if one order reads all of its dates:
    that of dmy_flag, or else the other one. In a file with both orders, the
    order is that of the dates of each specimen; where they can be read in
    either order, or no order reads them all, only the timestamps that do not
    depend on the order are given. A date that is none in either order, such as
    99/99/9999, says nothing about the order, but an order that puts a date in
    the future, or before 1970, is wrong, and such a date is never given. Dates
    with a year of two digits are read with the year first, unless another one in
    the file can only be read with the year last: next to 30-11-15, 05-12-15 is
    not a date in 2005, and they are all left blank.

    Args:
        blocks (list): for each specimen, the items of each measurement line;
            the date and the time are the sixth and the seventh
        dmy_flag (bool): the day comes before the month

    Returns:
        timestamps (list): for each specimen, the timestamp of each line: ""
            where there is no date, None where it cannot be read
        orders (list): for each specimen, the value of dmy_flag its dates are
            read with, or None if their order is not known
        either (bool): the dates of the file can be read in both orders, with
            different results
        example (str): the first date that can only be read in the order that
            is not that of dmy_flag, or ""
    """
    now = datetime.datetime.now(pytz.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    orders = [dmy_flag, not dmy_flag]

    def read(date, time):
        timestamps = []
        for day_first in orders:
            try:
                timestamps.append(_utrecht_timestamp(date, time, day_first))
            except ValueError:
                timestamps.append(None)
        return timestamps

    def possible(timestamp):
        return bool(timestamp) and "1970" < timestamp <= now

    # the order is shown by the dates alone, whether or not the time can be read
    dates = [[items[5].strip('" ') if len(items) > 6 else "" for items in rows] for rows in blocks]
    days = {date: read(date, "0:00") for specimen_dates in dates for date in specimen_dates if date}
    two_digits = [date for date in days if re.match(r'\d\d-\d\d?-\d\d?$', date)]
    year_last = [date for date in two_digits if not possible(days[date][0])
                 and any(map(possible, read(re.sub(r'(\d\d)$', r'20\1', date), "0:00")))]
    if two_digits and not year_last:
        print('-I- dates such as {} are read with the year first'.format(two_digits[0]))

    def orders_that_hold(specimen_dates):
        # a date that is the same in both orders, or in neither, says nothing
        pairs = [days[date] for date in specimen_dates if date and days[date][0] != days[date][1]]
        return [k for k in (0, 1) if all(possible(pair[k]) for pair in pairs)]

    file_orders = orders_that_hold([date for specimen_dates in dates for date in specimen_dates])
    timestamps, specimen_orders = [], []
    for rows, specimen_dates in zip(blocks, dates):
        pairs = [["", ""] if not date else [None, None] if year_last and date in two_digits else
                 [stamp if possible(stamp) else None for stamp in read(date, items[6])]
                 for items, date in zip(rows, specimen_dates)]
        hold = file_orders[:1] or orders_that_hold(specimen_dates)
        if len(hold) == 1:
            timestamps.append([pair[hold[0]] for pair in pairs])
            specimen_orders.append(orders[hold[0]])
        else:
            timestamps.append([first if first == second else None for first, second in pairs])
            specimen_orders.append(None if None in timestamps[-1] else dmy_flag)
    either = len(file_orders) == 2 and any(first != second for first, second in days.values())
    example = next((date for date, (first, second) in days.items() if possible(second) and not possible(first)), "")
    return timestamps, specimen_orders, either, example


def utrecht(mag_file, dir_path=".",  input_dir_path="", meas_file="measurements.txt",
            spec_file="specimens.txt", samp_file="samples.txt", site_file="sites.txt",
            loc_file="locations.txt", location="unknown", lat="", lon="", dmy_flag=False,
            noave=False, meas_n_orient=8, meth_code="LP-NO", specnum=0, samp_con='2',
            labfield=0, phi=None, theta=None):
    """
    Converts Utrecht magnetometer data files to MagIC files

    Each specimen block starts with a header line: name, a number, the sample
    azimuth and plunge (dip = plunge - 90), the volume in cm^3, and the bedding
    strike and dip. The strike follows the right-hand rule, so the dip
    direction written to the samples table is strike + 90; a bedding of 0, 0
    is taken as not recorded and left blank.

    Parameters
    ----------
    mag_file : str
        input file name
    dir_path : str
        working directory, default "."
    input_dir_path : str
        input file directory IF different from dir_path, default ""
    spec_file : str
        output specimen file name, default "specimens.txt"
    samp_file: str
        output sample file name, default "samples.txt"
    site_file : str
        output site file name, default "sites.txt"
    loc_file : str
        output location file name, default "locations.txt"
    append : bool
        append output files to existing files instead of overwrite, default False
    location : str
        location name, default "unknown"
    lat : float
        latitude, default ""
    lon : float
        longitude, default ""
    dmy_flag : bool
        the dates are day/month/year, default False (month/day/year). If only
        the other order reads the dates of the file, or of a specimen in a file
        with both orders, they are read in that order, with a warning. The
        timestamp of a measurement is left blank, with a warning, if its date
        cannot be read (e.g. 99/99/9999) or its order is not known.
    noave : bool
       do not average duplicate measurements, default False (so by default, DO average)
    meas_n_orient : int
        Number of different orientations in measurement (default : 8)
    meth_code : str
        sample method codes, default "LP-NO"
        e.g. [SO-MAG, SO-SUN, SO-SIGHT, ...]
    specnum : int
        number of trailing characters of the specimen name that designate the
        specimen; they are stripped to make the sample name. Default 0: each
        specimen is its own sample, which suits Utrecht names of the form
        site.specimen (KO_86.1) and keeps the orientation each header line
        gives its specimen. A fixed count would merge, for example,
        KO_86.10-KO_86.19 into one sample with the orientation of the first.
    samp_con : str
        sample/site naming convention, default '2', see info below
    labfield : float
        DC_FIELD in microTesla (default : 0)
    phi : float
        DC_PHI in degrees, the declination of the lab field in specimen coordinates
        (default : None, inferred from the data: the mean direction of the pTRMs gained at
        the in-field steps, the nearest coordinate axis when within 15 degrees of it, with a
        warning; left blank when it cannot be inferred)
    theta : float
        DC_THETA in degrees, its inclination (default : None, with phi)

    Returns
    ----------
    type - Tuple : (True or False indicating if conversion was successful, meas_file name written)

    Info
    ---------
    Sample naming convention:
        [1] XXXXY: where XXXX is an arbitrary length site designation and Y
            is the single character sample designation.  e.g., TG001a is the
            first sample from site TG001.    [default]
        [2] XXXX-YY: YY sample from site XXXX (XXX, YY of arbitrary length)
        [3] XXXX.YY: YY sample from site XXXX (XXX, YY of arbitrary length)
        [4-Z] XXXX[YYY]:  YYY is sample designation with Z characters from site XXX
        [5] site name = sample name
        [6] site name entered in site_name column in the orient.txt format input file  -- NOT CURRENTLY SUPPORTED
        [7-Z] [XXX]YYY:  XXX is site designation with Z characters from samples  XXXYYY


    """
    # initialize some stuff
    version_num = pmag.get_version()
    MeasRecs, SpecRecs, SampRecs, SiteRecs, LocRecs = [], [], [], [], []
    input_dir_path, output_dir_path = pmag.fix_directories(input_dir_path, dir_path)
    specnum = -int(specnum)
    samp_con, site_num, message = pmag.parse_samp_con(samp_con)
    if message:
        print(message)
        return False, message
    # not given: written as nan and inferred from the data
    infer_direction = phi in (None, "") or theta in (None, "")
    try:
        DC_FIELD = float(labfield)*1e-6
        DC_PHI = np.nan if infer_direction else float(phi)
        DC_THETA = np.nan if infer_direction else float(theta)
    except ValueError:
        raise ValueError(
            'problem with your dc parameters. please provide a labfield in microTesla and a phi and theta in degrees.')

    # format variables
    if not mag_file:
        return False, 'You must provide a Utrecht format file'
    mag_file = pmag.resolve_file_name(mag_file, input_dir_path)
    # need to add these
    meas_file = pmag.resolve_file_name(meas_file, output_dir_path)
    spec_file = pmag.resolve_file_name(spec_file, output_dir_path)
    samp_file = pmag.resolve_file_name(samp_file, output_dir_path)
    site_file = pmag.resolve_file_name(site_file, output_dir_path)
    loc_file = pmag.resolve_file_name(loc_file, output_dir_path)


    # parse data

    # Open up the Utrecht file and read the header information
    AF_or_T = mag_file.split('.')[-1]
    try:
        data = open(mag_file, 'r')
    except OSError as ex:
        print('-W- Could not open {}: {}'.format(mag_file, ex))
        return False, 'Could not open {}: {}'.format(mag_file, ex)
    line = data.readline().strip()
    line_items = line.split(',')
    operator = line_items[0]
    operator = operator.replace("\"", "").strip()
    machine = line_items[1] if len(line_items) > 1 else ""
    machine = machine.replace("\"", "").strip()
#    print("operator=", operator)
#    print("machine=", machine)

    # read in measurement data
    # every line is stripped of white space and its line ending, so that
    # none ends up in a header value (e.g. the bedding dip of the first specimen)
    def is_number(item):
        try:
            return np.isfinite(float(item))
        except ValueError:
            return False

    def name(items):
        return items[0].strip('" ')

    def listed(names):
        return ', '.join(names[:5]) + (', ...' if len(names) > 5 else '')

    headers, blocks, left_out = [], [], []
    in_block = False
    line = _utrecht_line(data)
    while line and line.strip('", ') != "END":
        items = [item.strip() for item in line.split(',')]
        # a header ends with numbers: the bedding, where a measurement has its date and time
        is_header = (len(items) > 6 and all(is_number(item) for item in items[2:7])
                     and not (is_number(items[0]) and is_number(items[1])))
        if line.strip('", ') == '9999':  # a spreadsheet may have added quotes or commas
            in_block = False
        elif not in_block or is_header:
            if in_block:
                print('-W- {}: no 9999 before the specimen {}'.format(mag_file, items[0]))
            headers.append(items)
            blocks.append([])
            in_block = True
        elif len(items) > 3 and all(is_number(item) for item in items[:4]):
            if any(float(item) for item in items[1:4]):
                blocks[-1].append(items)
            else:
                left_out.append('its moment is zero: ' + line)
        else:
            left_out.append('its line cannot be read: ' + line)
        line = _utrecht_line(data)
    data.close()
    for line in left_out[:10]:
        print('-W- {}: measurement left out, {}'.format(mag_file, line))
    if len(left_out) > 10:
        print('-W- {}: {} measurements left out in all'.format(mag_file, len(left_out)))
    if not any(blocks):
        print('-W- no measurements in ' + mag_file)
        return False, 'no measurements in ' + mag_file
    timestamps, orders, either, example = _utrecht_timestamps(blocks, dmy_flag)
    if AF_or_T.lower() == 'th':
        numbered = []
        for items, rows in zip(headers, blocks):
            steps = [float(row[0]) for row in rows]
            if len(steps) > 2 and (max(steps) <= 50 or max(steps) > 720 or
                                   len({step for step in steps if 0 < step <= 50}) > 3):
                numbered.append(name(items))
        if numbered:
            print('-W- {}: {} of {} specimens have no step above 50 degrees C, more than three below it, or one above '
                  '720 ({}); if their steps are numbers or AF steps, they are written as wrong temperatures'.format(
                      mag_file, len(numbered), len(blocks), listed(numbered)))
    else:
        heated = []
        for items, rows in zip(headers, blocks):
            steps = [float(row[0]) for row in rows]
            if any(step == 0 and any(steps[:k]) and any(steps[k:]) for k, step in enumerate(steps)):
                heated.append(name(items))
        if heated:
            print('-W- {}: the steps of {} of {} specimens go back to 0 and start again ({}); if the first ones are '
                  'temperatures (heating before the AF demagnetization), they are written as wrong AF steps'.format(
                      mag_file, len(heated), len(blocks), listed(heated)))

    # a name that is used again is the same specimen if its header is the same and its steps go on from
    # those before; otherwise it is another specimen, or another run, and gets a number
    specimen_names, parts, renamed = [], {}, []
    used_names = {name(items) for items in headers}
    for items, rows in zip(headers, blocks):
        values = [float(item) if is_number(item) else item for item in items[2:7]]
        steps = [float(row[0]) for row in rows]
        same_name = parts.setdefault(name(items), [])
        part = next((part for part in same_name if part['values'] == values and
                     (not steps or not part['steps'] or steps[0] > part['steps'][-1])), None)
        if part is None:
            part, number = {'specimen': name(items), 'values': values, 'steps': []}, 2
            while same_name and part['specimen'] in used_names:
                part['specimen'] = '{}_{}'.format(name(items), number)
                number += 1
            if same_name:
                renamed.append(part['specimen'])
            used_names.add(part['specimen'])
            same_name.append(part)
        part['steps'] += steps
        specimen_names.append(part['specimen'])
    if renamed:
        print('-W- {}: {} specimens have the name of another specimen, with another orientation, volume or bedding or '
              'with steps that start again; they are named {}'.format(mag_file, len(renamed), listed(renamed)))

    sample_orientations = {}
    for spec_name, line_items, rows, row_timestamps in zip(specimen_names, headers, blocks, timestamps):
        SpecRec, SampRec, SiteRec, LocRec = {}, {}, {}, {}
        free_string = line_items[1]
        free_string = free_string.replace("\"", "")
#        print("free_string=", free_string)
        dec = line_items[2]
#        print("dec=", dec)
        inc = line_items[3]
#        print("inc=", inc)
        volume = float(line_items[4])
        volume = volume * 1e-6  # enter volume in cm^3, convert to m^3
#        print("volume=", volume)
        bed_plane = line_items[5]
#        print("bed_plane=", bed_plane)
        bed_dip = line_items[6]
#        print("bed_dip=", bed_dip)

        # Configure et er_ tables
        # the site, and a sample of several specimens, from the name in the file, without the number added above
        name_in_file = name(line_items)
        sample_in_file = name_in_file[:specnum] if specnum != 0 else name_in_file
        site = pmag.parse_site(sample_in_file, samp_con, site_num)
        sample_name = sample_in_file if specnum != 0 else spec_name
        SpecRec['specimen'] = spec_name
        SpecRec['sample'] = sample_name
        if volume != 0:
            SpecRec['volume'] = volume
        if SpecRec not in SpecRecs:
            SpecRecs.append(SpecRec)
        sample_orientations.setdefault(sample_name, set()).add((float(dec), float(inc)))
        if sample_name != "" and sample_name not in [x['sample'] if 'sample' in list(x.keys()) else "" for x in SampRecs]:
            SampRec['sample'] = sample_name
            SampRec['azimuth'] = dec
            SampRec['dip'] = str(float(inc)-90)
            # the header gives the bedding as strike and dip (right-hand rule,
            # as Paleomagnetism.org reads it); MagIC wants the dip direction
            if bed_plane.strip() != "" and bed_dip.strip() != "":
                if float(bed_plane) == 0 and float(bed_dip) == 0:
                    pass  # no bedding recorded
                else:
                    SampRec['bed_dip_direction'] = '%g' % ((float(bed_plane) + 90.) % 360.)
                    SampRec['bed_dip'] = bed_dip
            SampRec['method_codes'] = meth_code
            SampRec['site'] = site
            SampRecs.append(SampRec)
        if site != "" and site not in [x['site'] if 'site' in list(x.keys()) else "" for x in SiteRecs]:
            SiteRec['site'] = site
            SiteRec['location'] = location
            SiteRec['lat'] = lat
            SiteRec['lon'] = lon
            SiteRecs.append(SiteRec)
        if location != "" and location not in [x['location'] if 'location' in list(x.keys()) else "" for x in LocRecs]:
            LocRec['location'] = location
            LocRec['lat_n'] = lat
            LocRec['lon_e'] = lon
            LocRec['lat_s'] = lat
            LocRec['lon_w'] = lon
            LocRecs.append(LocRec)

        # measurement data
        for items, timestamp in zip(rows, row_timestamps):
            step = items[0].strip()
            step = step.split('.')
            step_value = step[0]
            step_type = ""
            if len(step) == 2:
                step_type = step[1]
            if step_type.rstrip('0') in ('5', '25', '75'):  # part of the step (2.5, 7.50), not a code
                step_value = items[0]
            A = float(items[1])
            B = float(items[2])
            C = float(items[3])
#  convert to MagIC coordinates
            Z = -A
            X = -B
            Y = C
            cart = np.array([X, Y, Z]).transpose()
            direction = pmag.cart2dir(cart).transpose()
            measurement_dec = direction[0]
            measurement_inc = direction[1]
            # the data are in pico-Am^2 - this converts to Am^2
            magn_moment = direction[2] * 1.0e-12
            if volume != 0:
                # data volume normalized - converted to A/m
                magn_volume = direction[2] * 1.0e-12 / volume
#            print("magn_moment=", magn_moment)
#            print("magn_volume=", magn_volume)
            error = items[4] if len(items) > 4 else ""

            MeasRec = {}
            MeasRec["timestamp"] = timestamp or ""
            MeasRec["analysts"] = operator
            MeasRec["instrument_codes"] = "Utrecht_" + machine
            MeasRec["description"] = "free string = " + free_string
            MeasRec["citations"] = "This study"
            MeasRec['software_packages'] = version_num
            MeasRec["meas_temp"] = '%8.3e' % (273)  # room temp in kelvin
            MeasRec["quality"] = 'g'
            MeasRec["standard"] = 'u'
            # will be overwritten by measurements_methods3
            MeasRec["experiment"] = location + site + spec_name
            MeasRec["treat_step_num"] = location + site + spec_name + items[0]
            MeasRec["specimen"] = spec_name
            # MeasRec["treat_ac_field"] = '0'
            if AF_or_T.lower() == "th":
                MeasRec["treat_temp"] = '%8.3e' % (
                    float(step_value)+273.)  # temp in kelvin
                MeasRec['treat_ac_field'] = '0'
                lab_treat_type = "T"
            else:
                MeasRec['treat_temp'] = '273'
                MeasRec['treat_ac_field'] = '%10.3e' % (float(step_value)*1e-3)
                lab_treat_type = "AF"
            MeasRec['treat_dc_field'] = '0'
            # a step without a code is in zero field; thermal demagnetization
            # in Utrecht starts with the NRM at room temperature (20)
            if float(step_value) == 0 or (lab_treat_type == "T" and float(step_value) <= 25):
                meas_type = "LT-NO"
            else:
                meas_type = "LT-%s-Z" % lab_treat_type
            if step_type == '1' or step_type == '11':
                meas_type = "LT-%s-I" % lab_treat_type
                MeasRec['treat_dc_field'] = '%1.2e' % DC_FIELD
            elif step_type == '2' or step_type == '12':
                meas_type = "LT-PTRM-I"
                MeasRec['treat_dc_field'] = '%1.2e' % DC_FIELD
            elif step_type == '3' or step_type == '13':
                meas_type = "LT-PTRM-Z"
#            print("meas_type=", meas_type)
            MeasRec['treat_dc_field_phi'] = '%1.2f' % DC_PHI
            MeasRec['treat_dc_field_theta'] = '%1.2f' % DC_THETA
            MeasRec['method_codes'] = meas_type
            MeasRec["magn_moment"] = magn_moment
            if volume != 0:
                MeasRec["magn_volume"] = magn_volume
            MeasRec["dir_dec"] = measurement_dec
            MeasRec["dir_inc"] = measurement_inc
            MeasRec['dir_csd'] = error
            MeasRec['meas_n_orient'] = meas_n_orient
#            print(MeasRec)
            MeasRecs.append(MeasRec)

    conflicts = [sample for sample, orientations in sample_orientations.items() if len(orientations) > 1]
    if conflicts:
        print('-W- {}: {} samples have specimens of different orientations ({}); the samples table has that of the first. '
              'Use specnum=0 for one sample per specimen'.format(mag_file, len(conflicts), listed(conflicts)))

    names = {True: 'day/month/year', False: 'month/day/year'}
    other_order = orders.count(not dmy_flag)
    if other_order:
        print('-W- {}: the dates of {} of {} specimens are read as {}, because not all of them can be read as {} (e.g. {})'.format(
            mag_file, other_order, len(orders), names[not dmy_flag], names[bool(dmy_flag)], example))
    elif either:
        print('-W- {}: the dates can be read as month/day/year and as day/month/year, and are read as {}; '
              'set dmy_flag to {} if that is wrong'.format(mag_file, names[bool(dmy_flag)], not dmy_flag))
    blank = sum(stamps.count(None) for stamps in timestamps)
    if blank:
        print('-W- {}: the timestamps of {} of {} measurements are left blank, because the date or time cannot be read '
              'or the order of its day and month is not known'.format(mag_file, blank, len(MeasRecs)))

    con = cb.Contribution(output_dir_path, read_tables=[])

    # figures out method codes for measuremet data
    if infer_direction:
        _fill_lab_field_direction(MeasRecs, os.path.basename(mag_file), fallback='', fmt='%1.2f')
    MeasOuts = pmag.measurements_methods3(MeasRecs, noave)
    _fill_required_codes(SpecRecs, SampRecs, MeasOuts)
    con.add_magic_table_from_data(dtype='specimens', data=SpecRecs)
    con.add_magic_table_from_data(dtype='samples', data=SampRecs)
    con.add_magic_table_from_data(dtype='sites', data=SiteRecs)
    con.add_magic_table_from_data(dtype='locations', data=LocRecs)
    con.add_magic_table_from_data(dtype='measurements', data=MeasOuts)

    con.tables['specimens'].write_magic_file(custom_name=spec_file)
    con.tables['samples'].write_magic_file(custom_name=samp_file)
    con.tables['sites'].write_magic_file(custom_name=site_file)
    con.tables['locations'].write_magic_file(custom_name=loc_file)
    con.tables['measurements'].write_magic_file(custom_name=meas_file)

    return True, meas_file


### XPEEM experiments

def xpeem(output_dir_path="", input_dir_path="", spec_name="", spec_id="", spec_type="", citation="This study", spec_age="", spec_age_1s="", dating_method="GM-ARAR", dating_unit="Ga", method="LP-XPEEM-3", sitenames=[''], nb_samples=[''], paleoint=[''], paleoint_1s=[''], x_spacing=9.488e-9, y_spacing=9.709e-9, meas_num=1, exp_num=1):
    """
    Creates MagIC header file and converts average XPEEM text files into MagIC format for contribution to the MagIC database. The input text files are created from XPEEM average images and must be labelled as follows:
            identifier for the meteorite + interface + location (2 digit) + "-" + rotation (starting with "r") + energy level (on/off) + polarization (L/R)
            
            Example: TeA01-r1offR.txt

    Parameters
    -----------
    output_dir_path : str
        directory to output files to (default : current directory)
    input_dir_path : str
        directory to input files (default : current directory)
    spec_name : str
        specimen full name
    spec_id : str
        specimen short name, identifier
    spec_type : str
        specimen type
    citation : str
        citation (default : This study)
    spec_age : str
        age of the specimen
    spec_age_1s : str
        1 sigma uncertainty on the age of the specimen
    dating_method : str
        dating method (default : GM-ARAR)
    dating_unit : str
        dating unit (default : Ga)
    method : str
        experiment method (default : LP-XPEEM-3)
    sitenames : list of str
        list of names of sites (corresponds to the K-T interfaces)
    nb_samples : list of str
        list of numbers of samples for each site (corresponds to the locations on each K-T interfaces)
    paleoint : list of str
        list of paleointensities for each site
    paleoint_1s : list of str
        list of 1 sigma uncertainties in paleointensity for each site
    x_spacing : float
        set the x spacing of the measurement in meters. Default (LBNL ALS): 9.488e-9 m
    y_spacing : float
        set the y spacing of the measurement in meters. Default (LBNL ALS): 9.709e-9 m
    meas_num: int
        set the starting number for labeling measurement files. Default: 1
    exp_num: int
        set the starting number for labeling measurement files. Default: 1

    Returns
    -----------
    type - Tuple : (True or False indicating if conversion was successful,
        the folder of the measurement files or an error message)
    """

    input_dir_path, output_dir_path = pmag.fix_directories(input_dir_path or '.', output_dir_path)
    Header = dict()
    Header["name"] = spec_name
    Header["loc"] = spec_id
    Header["type"] = spec_type
    Header["citation"] = citation
    Header["age"] = spec_age
    Header["age_1s"] = spec_age_1s
    Header["datingmethod"] = dating_method
    Header["datingunit"] = dating_unit
    Header["methodcode"] = method
    Header["sites"] = sitenames
    Header["nbsamples"] = list(map(int,nb_samples))
    Header["paleoint"] = paleoint
    Header["paleoint_1s"] = paleoint_1s
    Header["samples"] = [[str(k).zfill(2) for k in np.arange(1,Header["nbsamples"][j]+1)] for j in np.arange(len(Header["nbsamples"]))]

    fp_header = open(os.path.join(output_dir_path, Header["name"]+'_MagIC_header.txt'),'w')
    ## Tab delimited locations ##
    fp_header.write('tab delimited'+'\t'+'locations'+'\n')
    fp_header.write('location'+'\t'+'location_type'+'\t'+'geologic_classes'+'\t'+'lithologies'+'\t'+'lat_s'+'\t'+'lat_n'+'\t'+'lon_w'+'\t'+'lon_e'+'\t'+'method_codes'+'\t'+'age'+'\t'+'age_sigma'+'\t'+'age_unit'+'\n')
    fp_header.write(Header["name"]+'\t'+'Meteorite'+'\t'+'Meteorite'+'\t'+Header["type"]+'\t'+'0'+'\t'+'0'+'\t'+'0'+'\t'+'0'+'\t'+Header["datingmethod"]+'\t'+Header["age"]+'\t'+Header["age_1s"]+'\t'+Header["datingunit"]+'\n')
    fp_header.write('>>>>>>>>>>'+'\n')
    
    ## Tab delimited sites ##
    fp_header.write('tab delimited'+'\t'+'sites'+'\n')
    fp_header.write('site'+'\t'+'location'+'\t'+'result_type'+'\t'+'result_quality'+'\t'+'citations'+'\t'+'geologic_classes'+'\t'+'geologic_types'+'\t'+'lithologies'+'\t'+'lat'+'\t'+'lon'+'\t'+'method_codes'+'\t'+'int_abs'+'\t'+'int_abs_sigma'+'\n')
    for ii in np.arange(len(Header["sites"])):
        fp_header.write('Interface '+Header["sites"][ii]+'\t'+Header["name"]+'\t'+'i'+'\t'+'g'+'\t'+Header["citation"]+'\t'+'Meteorite'+'\t'+'Meteorite'+'\t'+Header["type"]+'\t'+'0'+'\t'+'0'+'\t'+Header["methodcode"]+'\t'+Header["paleoint"][ii]+'\t'+Header["paleoint_1s"][ii]+'\n')
    fp_header.write('>>>>>>>>>>'+'\n')

    ## Tab delimited samples ##
    fp_header.write('tab delimited'+'\t'+'samples'+'\n')
    fp_header.write('sample'+'\t'+'site'+'\t'+'result_type'+'\t'+'result_quality'+'\t'+'method_codes'+'\t'+'citations'+'\t'+'geologic_classes'+'\t'+'geologic_types'+'\t'+'lithologies'+'\n')

    for ii in np.arange(len(Header["sites"])):
        for jj in np.arange(len(Header["samples"][ii])):
            col1 = Header["loc"]+Header["sites"][ii]+Header["samples"][ii][jj]
            col2 = 'Interface '+Header["sites"][ii]
            col3 = 'i'
            col4 = 'g'
            col5 = Header["methodcode"]
            col6 = Header["citation"]
            col7 = 'Meteorite'
            col8 = 'Meteorite'
            col9 = Header["type"]
            fp_header.write(col1+'\t'+col2+'\t'+col3+'\t'+col4+'\t'+col5+'\t'+col6+'\t'+col7+'\t'+col8+'\t'+col9+'\n')
    fp_header.write('>>>>>>>>>>'+'\n')

    ## Tab delimited specimens ##
    fp_header.write('tab delimited'+'\t'+'specimens'+'\n')
    fp_header.write('specimen'+'\t'+'sample'+'\t'+'result_quality'+'\t'+'method_codes'+'\t'+'citations'+'\t'+'geologic_classes'+'\t'+'geologic_types'+'\t'+'lithologies'+'\n')

    for ii in np.arange(len(Header["sites"])):
        for jj in np.arange(len(Header["samples"][ii])):
            col1 = Header["loc"]+Header["sites"][ii]+Header["samples"][ii][jj]
            col2 = Header["loc"]+Header["sites"][ii]+Header["samples"][ii][jj]
            col3 = 'g'
            col4 = Header["methodcode"]
            col5 = Header["citation"]
            col6 = 'Meteorite'
            col7 = 'Meteorite'
            col8 = Header["type"]
            fp_header.write(col1+'\t'+col2+'\t'+col3+'\t'+col4+'\t'+col5+'\t'+col6+'\t'+col7+'\t'+col8+'\n')
    fp_header.close()

    text_files_list=os.listdir(input_dir_path)
    if '.DS_Store' in text_files_list:
        text_files_list.remove('.DS_Store')
    if 'measurements' in text_files_list:
        text_files_list.remove('measurements')
    if Header["name"]+'_MagIC_header.txt' in text_files_list:
        text_files_list.remove(Header["name"]+'_MagIC_header.txt')
    meas_dir = os.path.join(output_dir_path, 'measurements')
    if not os.path.exists(meas_dir):
        os.mkdir(meas_dir)

    first_exp_num = exp_num
    for file in sorted(text_files_list):
        experiment_name, extension = os.path.splitext(file)
        if extension == '.txt' and os.path.isfile(os.path.join(input_dir_path, file)):
            print(("file=",file))
            specimen=file.split('-')[0]
            xf=open(os.path.join(input_dir_path, file),'r')
            line = xf.readline()
            if ',' in line:
                split_char=','
            elif '\t' in line:
                split_char='\t'
            elif '  ' in line:
                split_char=None  # any run of spaces
            else:
                message = '{}: the separator between values is not a comma, tab, or two spaces'.format(file)
                print('-E- ' + message)
                xf.close()
                return False, message
            mf=open(os.path.join(meas_dir, 'measurements'+str(exp_num)+'.txt'),'w')
            mf.write('tab\tmeasurements\n')
            mf.write('* experiment\t'+experiment_name+'\n')
            mf.write('* specimen\t'+ specimen+'\n')
            mf.write('* standard\tu\n')
            mf.write('* quality\tg\n')
            mf.write('* method_codes\t'+ Header["methodcode"]+'\n')
            mf.write('* citations\t'+ Header["citation"]+'\n')
            mf.write('* derived_value\t'+ 'XPEEM,*,10.1088/1742-6596/430/1/012127\n')
            mf.write('measurement\tderived_value\tmeas_pos_x\tmeas_pos_y\n')
            y=0
            while line != "":
                line=line.rstrip('\r\n')
                if not line.strip():  # blank line
                    line = xf.readline()
                    continue
                values=line.split(split_char)
                if values[-1].strip() == '':  # separator at the end of the line
                    values = values[:-1]
                x=0
                for value in values:
                    mline=str(meas_num)+'\t'+value.strip()+'\t'+str.format("{0:.7e}",x*x_spacing)+'\t'+str.format("{0:.7e}",y*y_spacing)+'\n'
                    mf.write(mline)
                    x+=1
                    meas_num+=1
                y+=1
                line = xf.readline()
            exp_num+=1
            xf.close()
            mf.close()

    if exp_num == first_exp_num:
        message = 'no .txt image files in {}'.format(input_dir_path)
        print('-E- ' + message)
        return False, message
    return True, meas_dir

def vftb(vftb_file, dir_path=".", input_dir_path="",
        meas_outfile="", spec_outfile="", samp_outfile="",
        site_outfile="", loc_outfile="", spec_infile="",
        samp_infile="", site_infile="",
        specimen="", specnum=0, samp_con="5", location="",
        instrument="", syn=False, syntype="",
        units="cgs", user='',lat="",lon="",age="",age_unit="",
        lith="",classes="",types="", experiment_type=""):
    """
    Convert VFTB format file to MagIC file(s)

    Parameters
    ----------
    vftb_file : str
        input file name
    dir_path : str
        working directory, default "."
    input_dir_path : str
        input file directory IF different from dir_path, default ""
    meas_outfile : str
        output measurement file name, default ""
        (default output is SPECNAME.magic)
    spec_outfile : str
        output specimen file name, default ""
        (default output is SPEC_specimens.txt)
    samp_outfile: str
        output sample file name, default ""
        (default output is SPEC_samples.txt)
    site_outfile : str
        output site file name, default ""
        (default output is SPEC_sites.txt)
    loc_outfile : str
        output location file name, default ""
        (default output is SPEC_locations.txt)
    samp_infile : str
        existing sample infile (not required), default ""
    site_infile : str
        existing site infile (not required), default ""
    specimen : str
        specimen name, default ""
        (default is to take base of input file name, e.g. SPEC.agm)
    specnum : int
        number of characters to designate a specimen, default 0
    samp_con : str
        sample/site naming convention, default '5', see info below
    location : str
        location name, default "unknown"
    instrument : str
        instrument name, default ""
    syn : bool
       synthetic, default False
    syntype : str
       synthetic type, default ""
    units : str
       units, ['cgs','SI']  default "cgs": the field in Oe ('cgs') or tesla
       ('SI'); used only when the column names of the file do not give the
       units (e.g. "field / Oe", "temp / centigrade"). Temperatures are in
       degrees C unless the column names say kelvin.
    user : user name
    experiment_type : str
       kind of curve in the file, one of
           'thermomagnetic' : induced magnetization against temperature (LP-IMT)
           'irm' : IRM acquisition (LP-IRM)
           'backfield' : DC demagnetization of an IRM (LP-IRM-DCD)
           'hysteresis' : hysteresis loop (LP-HYS)
       default "" takes it from the file extension as written by the VFTB
       software (.rmp, .irm, .coe, .hys) and is 'thermomagnetic' for any other
       extension
    required metadata for MagIC contributions:
        age, age_unit, lat,lon,lithologies,geologic_classes,geologic_types 
        see https://www2.earthref.org/MagIC/data-models/3.0 
           and
        https://www2.earthref.org/vocabularies/controlled  
           for specifics

    Returns
    ---------
    Tuple : (True or False indicating if conversion was successful, meas_file name written)

    Info
    --------
    Sets:
        A file can hold several sets ("Set 1:", "Set 2:"). Those of a
        thermomagnetic curve are its warming and cooling runs, and stay in one
        experiment. Each set of another curve is an experiment of its own
        (<specimen>_LP-HYS_1, <specimen>_LP-HYS_2).

    Sample naming convention:
        [1] XXXXY: where XXXX is an arbitrary length site designation and Y
            is the single character sample designation.  e.g., TG001a is the
            first sample from site TG001.    [default]
        [2] XXXX-YY: YY sample from site XXXX (XXX, YY of arbitrary length)
        [3] XXXX.YY: YY sample from site XXXX (XXX, YY of arbitrary length)
        [4-Z] XXXX[YYY]:  YYY is sample designation with Z characters from site XXX
        [5] site name = sample name
        [6] site name entered in site_name column in the orient.txt format input file  -- NOT CURRENTLY SUPPORTED
        [7-Z] [XXX]YYY:  XXX is site designation with Z characters from samples  XXXYYY


    """
    # initialize some stuff
    citations = 'This study'
    version_num = pmag.get_version()
    Samps, Sites = [], []
    #noave = 1

    # get args
    input_dir_path, output_dir_path = pmag.fix_directories(input_dir_path, dir_path)
    specnum = - int(specnum)
    if not specimen:
        # grab the specimen name from the input file name
        specimen = os.path.basename(vftb_file).split('.')[0]
    if meas_outfile=="":
        meas_outfile = specimen + '.magic'
    if spec_outfile=="":
        spec_outfile = specimen + '_specimens.txt'
    if samp_outfile=="":
        samp_outfile = specimen + '_samples.txt'
    if site_outfile=="":
        site_outfile = specimen + '_sites.txt'
    if loc_outfile=="":
        loc_outfile = specimen + '_locations.txt'
    samp_con, Z, message = pmag.parse_samp_con(samp_con)
    if message:
        print(message)
        return False, message

    # read stuff in
    version_num = pmag.get_version()
    if site_infile:
        Sites, file_type = pmag.magic_read(site_infile)
    if samp_infile:
        Samps, file_type = pmag.magic_read(samp_infile)
    if spec_infile:
        Specs, file_type = pmag.magic_read(spec_infile)
    if not vftb_file:
        print(__doc__)
        print("vftb_file field is required option")
        return False, "vftb_file field is required option"
    vftb = pmag.resolve_file_name(vftb_file, input_dir_path)
    if not os.path.isfile(vftb):
        print("-W- You are trying to open a file: {} that does not exist".format(vftb))
        print("you must provide a valid vftb_file")
        return False, "you must provide a valid vftb_file"
    # the kind of curve, from the extension the VFTB software gives the file
    experiment_types = {'thermomagnetic': 'LP-IMT', 'irm': 'LP-IRM',
                        'backfield': 'LP-IRM-DCD', 'hysteresis': 'LP-HYS'}
    if not experiment_type:
        extension = os.path.splitext(vftb)[1].lower()
        experiment_type = {'.rmp': 'thermomagnetic', '.irm': 'irm', '.coe': 'backfield',
                           '.hys': 'hysteresis'}.get(extension, 'thermomagnetic')
    if experiment_type not in experiment_types:
        message = "experiment_type must be one of: " + ", ".join(experiment_types)
        print(message)
        return False, message
    meth = experiment_types[experiment_type]
# read in file:
    with open(vftb, 'r', encoding='latin-1') as f:
        lines = [line.rstrip('\r\n') for line in f]
    mass=0
    if lines and 'mg' in lines[0].split(':')[-1]:
        mass=float(lines[0].split(':')[-1].split()[0])
    # the units of field and temperature, from the column names when they give
    # them (e.g. "field / Oe", "temp / centigrade"), otherwise from units
    field_factor = 1e-4 if units != 'SI' else 1.  # Oe or tesla to tesla
    temperature_offset = 273.  # degrees C to kelvin
    column_names = [line for line in lines if 'field' in line and '/' in line]
    positions = {'B': 0, 'M': 1, 'T': 2}
    if column_names:
        names = [name.split('/', 1)[0].strip(' "') for name in column_names[0].split('\t')]
        if not all(name in names for name in ('field', 'mag', 'temp')):
            message = '{}: the columns field, mag and temp, separated by tabs, are needed, and the file has {}'.format(
                vftb_file, ', '.join(name for name in names if name))
            print('-E- ' + message)
            return False, message
        positions = {'B': names.index('field'), 'M': names.index('mag'), 'T': names.index('temp')}
        columns = [name.split('/', 1)[-1].strip() for name in column_names[0].split('\t')]
        field_unit, temperature_unit = columns[positions['B']], columns[positions['T']].lower()
        if field_unit in ('Oe', 'mT', 'T'):
            field_factor = {'Oe': 1e-4, 'mT': 1e-3, 'T': 1.}[field_unit]
        if temperature_unit in ('k', 'kelvin'):
            temperature_offset = 0.
    # the data lines, with the number of the set (a "Set n:" line begins one), without the header
    # lines (name and weight, column names) and empty lines
    rows, sets, set_number = [], [], 0
    for line in lines:
        if 'Set' in line:
            set_number += 1
        elif line.strip() and 'name' not in line and 'field' not in line:
            rows.append(line.split('\t'))
            sets.append(set_number)
    try:
        df = pd.DataFrame({column: [float(row[k]) for row in rows] for column, k in positions.items()})
        if df.empty or not column_names and {len(row) for row in rows} != {6}:
            raise ValueError
    except (ValueError, IndexError):
        message = '{} is not a VFTB file: no table of the columns field, mag and temp'.format(vftb_file)
        print('-E- ' + message)
        return False, message
    sets = np.unique(sets, return_inverse=True)[1] + 1
    meas_df=pd.DataFrame(columns=['specimen','quality','method_codes','citations'])
    meas_df['magn_mass']=df['M'].values # emu/g, numerically equal to Am^2/kg
    # field in tesla, rounded to remove the binary residue of the conversion
    # (-55.2 Oe is -0.00552 T, not -0.005520000000000001)
    field=np.round(df['B'].values*field_factor, 10)
    if experiment_type == 'thermomagnetic':
        # a thermomagnetic curve whose field was not recorded gives the field as
        # -999 on every line (the missing value of the VFTB software); it is left
        # empty rather than read as -999 Oe (a step of a back-field curve can be a
        # real -999 Oe, so only these curves are checked)
        field = np.where(df['B'].values == -999, np.nan, field)
    temperature=np.round(df['T'].values+temperature_offset, 10) # temperature in kelvin
    #if mass:
    #    meas_df['magn_moment']=meas_df['magn_mass']*mass
    if user:
        meas_df['analysts']=user
    if instrument:
        meas_df['instrument_codes']=instrument
    meas_df['citations']='This study'
    meas_df['method_codes']=meth
    meas_df['experiment'] = specimen + '_' + meth
    meas_df['specimen']=specimen
    if experiment_type == 'thermomagnetic':
        # induced magnetization measured in the field and at the temperature of each point
        # (meas_field_dc and meas_temp, as for hysteresis loops and for the low-temperature
        # curves that pmagpy.rockmag reads)
        meas_df['meas_field_dc']=field
        meas_df['meas_temp']=temperature
        meas_df['treat_dc_field']=0
        # a set warms up to its highest temperature and cools after it; one that rises (or falls) by
        # less than 5 % of its range before (after) its highest temperature only cools (or warms).
        # The VFTB software can begin the cooling set a few points before the highest temperature
        # (e.g. 302 C at the end of set 1, then 305, 305, 306, 305 ... in set 2): the points up
        # to the highest temperature still warm when the set before ended below it
        last_temperature = None
        for number in np.unique(sets):
            in_set = np.flatnonzero(sets == number)
            Ts = temperature[in_set]
            peak, margin = Ts.argmax(), 0.05*(Ts.max() - Ts.min())
            if Ts[peak] - Ts[0] < margin:
                if peak == 0 or last_temperature is None or last_temperature >= Ts[peak]:
                    peak = -1
            elif Ts[peak] - Ts[-1] < margin:
                peak = len(Ts)
            meas_df.loc[in_set, 'method_codes'] = np.where(np.arange(len(Ts)) <= peak, 'LP-IMT:LP-MW', 'LP-IMT:LP-MC')
            last_temperature = Ts[-1]
        meas_df['description'] = "Variable field temperature measurements"
    elif experiment_type == 'hysteresis':
        # magnetization measured in the field
        meas_df['meas_field_dc']=field
        meas_df['treat_dc_field']=0
        meas_df['meas_temp']=temperature
        meas_df['description'] = "Hysteresis loop"
    else:
        # remanence measured after the field was applied: IRM acquisition, or
        # DC demagnetization (back field) of a saturation IRM
        meas_df['treat_dc_field']=field
        meas_df['meas_field_dc']=0
        meas_df['meas_temp']=temperature
        meas_df['description'] = "IRM acquisition" if experiment_type == 'irm' else "Back-field demagnetization of an IRM"
    if experiment_type != 'thermomagnetic' and sets[-1] > 1:
        # each set is a curve of its own (e.g. measured before and after a heating)
        meas_df['experiment'] = [specimen + '_' + meth + '_' + str(k) for k in sets]
        meas_df['description'] = [text + ', set {} of {}'.format(k, sets[-1])
                                  for text, k in zip(meas_df['description'], sets)]
        print('-W- {} has {} sets, written as separate experiments'.format(vftb_file, sets[-1]))
    meas_df['standard'] = 'u'
    meas_df['treat_step_num'] = np.round(range(1,len(meas_df)+1),0)
    meas_df['measurement'] = [specimen + '_' + meth + '-' + str(k) for k in range(1, len(meas_df) + 1)]
    meas_df['software_packages'] = version_num
    meas_df['quality']='g'
    MeasRecs=meas_df.to_dict('records')
    SpecRecs, SampRecs, SiteRecs, LocRecs = [], [], [], []
    ##################################
    if True:
       MeasRec, SpecRec, SampRec, SiteRec, LocRec = {}, {}, {}, {}, {}
       if not syn:
            if specnum != 0:
                sample = specimen[:specnum]
            else:
                sample = specimen
            samp = pmag.get_dictitem(Samps, 'sample', sample, 'T')
            if len(samp) > 0:  # the site given by samp_infile
                site = samp[0]["site"]
            elif site_infile and Sites:  # if samp_infile was provided AND yielded sample data
                sites = pmag.get_dictitem(Sites, 'sample', sample, 'T')
                if len(sites) > 0:
                    site = sites[0]["site"]
                else:
                    site = ''
            else:
                site = pmag.parse_site(sample, samp_con, Z)
            if location != '' and location not in [x['location'] if 'location' in list(x.keys()) else '' for x in LocRecs]:
                LocRec['location'] = location
                LocRecs.append(LocRec)
            if site != '' and site not in [x['site'] if 'site' in list(x.keys()) else '' for x in SiteRecs]:
                SiteRec['location'] = location
                SiteRec['site'] = site
                SiteRec['method_codes']=meth
                SiteRec['citations']='This Study'
                SiteRec['lat']=lat
                SiteRec['lon']=lon
                SiteRec['location']=location
                SiteRec['age']=age
                SiteRec['age_unit']=age_unit
                SiteRec['geologic_classes']=classes
                SiteRec['geologic_types']=types
                SiteRec['lithologies']=lith
                
                SiteRecs.append(SiteRec)
            if sample != '' and sample not in [x['sample'] if 'sample' in list(x.keys()) else '' for x in SampRecs]:
                SampRec['site'] = site
                SampRec['sample'] = sample
                SampRec['method_codes'] = meth
                SampRec['citations'] = 'This study'
                SampRecs.append(SampRec)
            if specimen != '' and specimen not in [x['specimen'] if 'specimen' in list(x.keys()) else '' for x in SpecRecs]:
                SpecRec["specimen"] = specimen
                SpecRec['sample'] = sample
                SpecRec['method_codes'] = meth
                SpecRec['citations'] = 'This study'
                if mass:
                    SpecRec['weight'] = '%8.3e' % (mass * 1e-6)  # mg to kg
                SpecRecs.append(SpecRec)
       if syn:
            SampRec["material_type"] = syntype
            if specnum != 0:
                sample = specimen[:specnum]
            else:
                sample = specimen
            site = pmag.parse_site(sample, samp_con, Z)
            if location != '' and location not in [x['location'] if 'location' in list(x.keys()) else '' for x in LocRecs]:
                LocRec['location'] = location
                LocRecs.append(LocRec)
            if site != '' and site not in [x['site'] if 'site' in list(x.keys()) else '' for x in SiteRecs]:
                SiteRec['location'] = location
                SiteRec['site'] = site
                SiteRec['method_codes'] = meth
                SiteRec['citations'] = 'This Study'
                SiteRecs.append(SiteRec)
            if sample != '' and sample not in [x['sample'] if 'sample' in list(x.keys()) else '' for x in SampRecs]:
                SampRec['site'] = site
                SampRec['sample'] = sample
                SampRec['method_codes'] = meth
                SampRec['citations'] = 'This Study'
                SampRecs.append(SampRec)
            if specimen != '' and specimen not in [x['specimen'] if 'specimen' in list(x.keys()) else '' for x in SpecRecs]:
                SpecRec["specimen"] = specimen
                SpecRec['sample'] = sample
            MeasRecs.append(MeasRec)
#
    meas_outfile = pmag.resolve_file_name(meas_outfile, output_dir_path)
    pmag.magic_write(meas_outfile,meas_df,file_type='measurements',dataframe=True)
    _fill_required_codes(SpecRecs, SampRecs, meas_df.to_dict('records'))
    con = cb.Contribution(output_dir_path, read_tables=[])
    # create MagIC tables
    con.add_magic_table_from_data(dtype='specimens', data=SpecRecs)
    con.add_magic_table_from_data(dtype='samples', data=SampRecs)
    con.add_magic_table_from_data(dtype='sites', data=SiteRecs)
    con.add_magic_table_from_data(dtype='locations', data=LocRecs)
    #con.add_magic_table_from_data(dtype='measurements', data=MeasRecs)
    # write MagIC tables to file
    con.write_table_to_file('specimens', custom_name=spec_outfile)
    con.write_table_to_file('samples', custom_name=samp_outfile)
    con.write_table_to_file('sites', custom_name=site_outfile)
    con.write_table_to_file('locations', custom_name=loc_outfile)
    #con.write_table_to_file('measurements', custom_name=meas_outfile)
    
    return True, meas_outfile
