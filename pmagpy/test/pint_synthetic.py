"""Synthetic MagIC paleointensity studies with known answers, for the tests.

Ideal single-domain Thellier experiments (IZZI, Coe, Aitken and the original
Thellier-Thellier), optionally anisotropic, non-linear and cooling-rate
dependent, written as MagIC 3 tables so that they go through the same reader
as a real study. The unblocking spectrum, the ancient and laboratory fields and
the TRM tensor are all chosen here, so every statistic has a known value: the
intensity is exact, and the alteration checks are zero unless ``check_bias``
puts an alteration in on purpose.

Adapted from the scripts of the 12/16/2026 Intensity science review.
"""
import os

import numpy as np
import pandas as pd

KELVIN = 273.0


def dir_to_vec(dec, inc, moment=1.0):
    """Cartesian vector of a direction in degrees."""
    dec_rad, inc_rad = np.radians(dec), np.radians(inc)
    return moment * np.array([np.cos(inc_rad) * np.cos(dec_rad),
                              np.cos(inc_rad) * np.sin(dec_rad), np.sin(inc_rad)])


def vec_to_dir(vec):
    """Declination, inclination (degrees) and length of a vector."""
    vec = np.asarray(vec, float)
    length = np.linalg.norm(vec)
    return (np.degrees(np.arctan2(vec[1], vec[0])) % 360,
            np.degrees(np.arcsin(vec[2] / length)), length)


def s6_to_tensor(s):
    """The symmetric tensor of six MagIC ``aniso_s`` elements."""
    s1, s2, s3, s4, s5, s6 = s
    return np.array([[s1, s4, s6], [s4, s2, s5], [s6, s5, s3]])


def write_table(path, name, rows):
    frame = pd.DataFrame(rows)
    with open(path, "w") as handle:
        handle.write(f"tab\t{name}\n")
        frame.to_csv(handle, sep="\t", index=False)


class Specimen:
    """One synthetic specimen.

    Args:
        name: specimen name; its sample is the name without a final letter.
        banc_uT: the ancient field.
        blab_uT: the laboratory field.
        temps_c: treatment temperatures in °C; the first (20) is the NRM.
        unblock: cumulative fraction of the NRM unblocked at each temperature.
        nrm_dir: direction of the NRM of an isotropic specimen.
        anc_dir: direction of the ancient field (defaults to ``nrm_dir``).
        lab_dir: direction (dec, inc) of the laboratory field.
        tensor: six TRM-anisotropy tensor elements (``aniso_s`` order), or None.
        nlt: (A1, A2) of a TRM = A1 tanh(A2 B) acquisition, or None for linear.
        protocol: 'IZZI', 'Coe', 'Aitken' or 'TT'.
        cr: (slope, lab rate, ancient rate) of TRM against ln(lab/ancient rate).
    """

    def __init__(self, name, banc_uT, blab_uT=40.0, temps_c=None, unblock=None,
                 nrm_dir=(30.0, 50.0), anc_dir=None, lab_dir=(0.0, 90.0), moment=1e-6,
                 tensor=None, nlt=None, protocol="IZZI", cr=None):
        self.name = name
        self.banc = banc_uT * 1e-6
        self.blab = blab_uT * 1e-6
        self.temps = np.array(temps_c if temps_c is not None else
                              [20, 100, 200, 300, 350, 400, 450, 500, 525, 550, 565, 580], float)
        if unblock is None:
            fraction = (self.temps - 20) / (580 - 20)
            unblock = 0.98 * fraction ** 1.5
        self.unblocked = np.asarray(unblock, float)
        self.lab_dir = lab_dir
        self.lab = dir_to_vec(*lab_dir)
        self.chi = np.eye(3) if tensor is None else s6_to_tensor(tensor)
        self.nlt = nlt
        self.protocol = protocol
        self.cr = cr
        self.anc = dir_to_vec(*(anc_dir if anc_dir is not None else nrm_dir))
        self.moment = moment

    def trm(self, field_T, direction):
        """The full TRM acquired in a field of this strength and direction."""
        if self.nlt is None:
            magnitude = field_T
        else:
            _, a2 = self.nlt
            magnitude = np.tanh(a2 * field_T) / a2
        return self.moment / 50e-6 * magnitude * (self.chi @ direction)

    def nrm(self):
        vec = self.trm(self.banc, self.anc)
        if self.cr is not None:
            slope, lab_rate, anc_rate = self.cr
            vec = vec * (1 + slope * np.log(lab_rate / anc_rate))
        return vec

    def remaining(self, k):
        """The NRM left after heating to temperature ``k``."""
        return self.nrm() * (1 - self.unblocked[k])

    def ptrm(self, k):
        """The pTRM gained in the laboratory field up to temperature ``k``."""
        return self.trm(self.blab, self.lab) * self.unblocked[k]


def measurement_rows(spec, ptrm_checks=True, tails=True, additivity=False, check_bias=0.0,
                     check_after="Z", tt_checks=False):
    """The MagIC measurement rows of one specimen.

    Args:
        check_after: 'Z' puts each pTRM check straight after a zero-field step
            (the usual practice); 'I' puts it straight after the in-field step
            of a Coe pair, in the same field.
        tt_checks: for the Thellier-Thellier protocol, add a pTRM check to the
            temperature before last after each pair, in the field antiparallel
            to the pair's second step.
    """
    rows = []
    sequence = [0]
    experiment = {"IZZI": "LP-PI-TRM:LP-PI-BT-IZZI", "Coe": "LP-PI-TRM:LP-PI-TRM-ZI",
                  "Aitken": "LP-PI-TRM:LP-PI-TRM-IZ", "TT": "LP-PI-TRM:LP-PI-II"}[spec.protocol]

    def add(kind, k, vec, field=0.0, extra="", phi=None, theta=None):
        dec, inc, moment = vec_to_dir(vec)
        code = {"NRM": "LT-NO", "Z": "LT-T-Z", "I": "LT-T-I", "CK": "LT-PTRM-I",
                "TAIL": "LT-PTRM-MD", "AC": "LT-PTRM-AC"}[kind]
        sequence[0] += 1
        rows.append({"measurement": f"{spec.name}-{sequence[0]}", "experiment": f"{spec.name}-PI",
                     "specimen": spec.name, "sequence": sequence[0],
                     "method_codes": code + ":" + experiment + (":" + extra if extra else ""),
                     "treat_temp": spec.temps[k] + KELVIN, "treat_dc_field": field,
                     "treat_dc_field_phi": spec.lab_dir[0] if phi is None else phi,
                     "treat_dc_field_theta": spec.lab_dir[1] if theta is None else theta,
                     "magn_moment": moment, "dir_dec": dec, "dir_inc": inc, "quality": "g"})

    add("NRM", 0, spec.remaining(0))
    anti_phi, anti_theta = (spec.lab_dir[0] + 180) % 360, -spec.lab_dir[1]
    for k in range(1, len(spec.temps)):
        if spec.protocol == "TT":
            add("I", k, spec.remaining(k) + spec.ptrm(k), spec.blab)
            add("I", k, spec.remaining(k) - spec.ptrm(k), spec.blab, phi=anti_phi, theta=anti_theta)
            if tt_checks and k >= 2:
                # in the +field: the pTRM below T_{k-1} turns from -p to +p
                j = k - 1
                add("CK", j, spec.remaining(k) - spec.ptrm(k)
                    + 2 * spec.ptrm(j) * (1 + check_bias), spec.blab)
            continue
        order = {"IZZI": ("Z", "I") if k % 2 else ("I", "Z"), "Coe": ("Z", "I"),
                 "Aitken": ("I", "Z")}[spec.protocol]
        pair = "LP-PI-TRM-ZI" if order == ("Z", "I") else "LP-PI-TRM-IZ"
        if spec.protocol != "IZZI":
            pair = ""
        for step in order:
            if step == "Z":
                add("Z", k, spec.remaining(k), 0.0, pair)
                if ptrm_checks and check_after == "Z" and k >= 3 and k % 2 == 1:
                    j = k - 2
                    add("CK", j, spec.remaining(k) + spec.ptrm(j) * (1 + check_bias), spec.blab)
            else:
                add("I", k, spec.remaining(k) + spec.ptrm(k), spec.blab, pair)
                if ptrm_checks and check_after == "I" and k >= 3 and k % 2 == 1:
                    # the check re-acquires the pTRM below T_j, which the in-field
                    # step has just given it: the vector is the in-field step's
                    add("CK", k - 2, spec.remaining(k) + spec.ptrm(k), spec.blab)
        if tails and k >= 2 and k % 2 == 1 and order[-1] == "I":
            add("TAIL", k, spec.remaining(k), 0.0)
        if additivity and k >= 3 and k % 4 == 3 and order[-1] == "I":
            j = k - 2
            add("AC", j, spec.remaining(k) + spec.ptrm(k) - spec.ptrm(j), 0.0)
    return rows


def atrm_rows(spec, temp_c=580.0, start_seq=1000):
    """A six-position ATRM experiment at ``temp_c``, each position after a zero-field baseline."""
    rows = []
    positions = [(0., 0.), (90., 0.), (0., 90.), (180., 0.), (270., 0.), (0., -90.)]
    seq = start_seq
    for dec, inc in positions:
        base = np.zeros(3) + 1e-15
        for vec, field, code in ((base, 0.0, "LT-T-Z"),
                                 (base + spec.trm(spec.blab, dir_to_vec(dec, inc)), spec.blab, "LT-T-I")):
            vdec, vinc, moment = vec_to_dir(vec)
            seq += 1
            rows.append({"measurement": f"{spec.name}-A{seq}", "experiment": f"{spec.name}-ATRM",
                         "specimen": spec.name, "sequence": seq,
                         "method_codes": code + ":LP-AN-TRM", "treat_temp": temp_c + KELVIN,
                         "treat_dc_field": field, "treat_dc_field_phi": dec,
                         "treat_dc_field_theta": inc, "magn_moment": moment, "dir_dec": vdec,
                         "dir_inc": vinc, "quality": "g", "treat_step_num": seq - start_seq})
    return rows


def nlt_rows(spec, fields_uT=(10, 20, 40, 60, 80, 100), start_seq=2000, temp_c=580.0):
    """TRM acquisition at several fields (the non-linear TRM experiment)."""
    rows = []
    seq = start_seq
    for field in fields_uT:
        dec, inc, moment = vec_to_dir(spec.trm(field * 1e-6, spec.lab))
        seq += 1
        rows.append({"measurement": f"{spec.name}-N{seq}", "experiment": f"{spec.name}-TRM",
                     "specimen": spec.name, "sequence": seq,
                     "method_codes": "LT-T-I:LP-TRM", "treat_temp": temp_c + KELVIN,
                     "treat_dc_field": field * 1e-6, "treat_dc_field_phi": spec.lab_dir[0],
                     "treat_dc_field_theta": spec.lab_dir[1], "magn_moment": moment,
                     "dir_dec": dec, "dir_inc": inc, "quality": "g"})
    return rows


def cooling_rate_rows(spec, rates_K_per_min, start_seq=3000, temp_c=580.0):
    """TRMs at several cooling rates, ending with a repeat at the laboratory rate."""
    slope, lab_rate, _ = spec.cr
    rows = []
    seq = start_seq
    rates = list(rates_K_per_min) + [lab_rate]
    for k, rate in enumerate(rates):
        vec = spec.trm(spec.blab, spec.lab) * (1 + slope * np.log(lab_rate / rate))
        dec, inc, moment = vec_to_dir(vec)
        seq += 1
        code = "LT-T-I" if k < len(rates_K_per_min) else "LT-PTRM-I"
        rows.append({"measurement": f"{spec.name}-C{seq}", "experiment": f"{spec.name}-CR",
                     "specimen": spec.name, "sequence": seq,
                     "method_codes": code + ":LP-CR-TRM", "treat_temp": temp_c + KELVIN,
                     "treat_dc_field": spec.blab, "treat_dc_field_phi": spec.lab_dir[0],
                     "treat_dc_field_theta": spec.lab_dir[1], "magn_moment": moment,
                     "dir_dec": dec, "dir_inc": inc, "quality": "g",
                     "description": f"{rate} : K/min"})
    return rows


def write_study(path, specs, extra_rows=(), site_lat=30.0, sample_cooling=None,
                specimen_rows=None, site_rows=None, **kw):
    """Write a MagIC 3 directory with one site holding ``specs``; returns ``path``."""
    os.makedirs(path, exist_ok=True)
    meas = []
    for spec in specs:
        meas += measurement_rows(spec, **kw)
    meas += list(extra_rows)
    write_table(os.path.join(path, "measurements.txt"), "measurements", meas)
    spec_table = [{"specimen": s.name,
                   "sample": s.name[:-1] if s.name[-1].isalpha() else s.name + "s"} for s in specs]
    if specimen_rows:
        spec_table += specimen_rows
    write_table(os.path.join(path, "specimens.txt"), "specimens", spec_table)
    samples = sorted({r["sample"] for r in spec_table})
    sample_table = [{"sample": s, "site": "site1"} for s in samples]
    if sample_cooling is not None:
        for row in sample_table:
            row["cooling_rate"] = sample_cooling
    write_table(os.path.join(path, "samples.txt"), "samples", sample_table)
    sites = site_rows or [{"site": "site1", "location": "loc1", "lat": site_lat, "lon": 10.0}]
    write_table(os.path.join(path, "sites.txt"), "sites", sites)
    write_table(os.path.join(path, "locations.txt"), "locations", [{"location": "loc1"}])
    return path
