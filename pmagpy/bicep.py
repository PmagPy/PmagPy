"""
BiCEP: Bias Corrected Estimation of Paleointensity.

Cych, B., Morzfeld, M., & Tauxe, L. (2021). Bias Corrected Estimation of
Paleointensity (BiCEP): An improved methodology for obtaining paleointensity
estimates. Geochemistry, Geophysics, Geosystems, 22, e2021GC009755.
https://doi.org/10.1029/2021GC009755

The idea: a specimen's paleointensity estimate is biased in proportion to how
curved its Arai plot is, so instead of accepting or rejecting specimens one at
a time, fit every specimen in a site at once under the constraint that its
estimate ``B_j`` is linear in its Arai curvature ``k_j``,

    B_j = B_site + c k_j + e_j ,        e_j ~ Normal(0, sigma_B)

and read the site paleointensity off the intercept. Each specimen contributes a
circle fitted to its own Arai plot, so a specimen whose plot is poorly
described by a line *or* a circle has an uncertain ``k_j`` and little influence
on the site fit, while a linear specimen pins it down.

This is an independent implementation from the paper, not a port: the
reference GUI (https://github.com/bcych/BiCEP_GUI) declares CC BY-SA 4.0 in
its repository while its package metadata says MIT, and that conflict is not
ours to resolve, so no code was taken from it. Please cite the paper above
whenever a result from this module is published.

Samplers
--------
``mcmc``      the sampler used by default ('auto'), locally and in the browser
              alike, so that the two give the same numbers: an adaptive
              Metropolis-within-Gibbs sampler over the posterior of
              :func:`log_posterior`, in numpy (see :func:`_run_mcmc`). No extra
              dependency, deterministic for a given seed.
``stan``      EXPERIMENTAL, and not the same model: see :data:`STAN_MODEL`. Only
              run when asked for by name, and only where cmdstanpy is installed.
``bootstrap`` not a posterior at all: a weighted straight-line fit of B_j on
              k_j with a bootstrap interval. Instant, useful while choosing
              specimens, and always labelled as an approximation.

Convergence
-----------
A run counts as converged when the split R-hat of B_site is below
:data:`R_HAT_MAX` (1.01) and its effective sample size is at least
:data:`ESS_MIN` (400), the thresholds of Vehtari et al. (2021, Bayesian
Analysis 16, 667-718, doi:10.1214/20-BA1221) for four chains; this module uses
the split (not rank-normalised) R-hat. The reference BiCEP_GUI flags a worst
R-hat outside 0.9-1.1 or an effective sample size of B_site below 1000
(``gui.py``); the paper itself was not consulted on this point.
"""
from __future__ import annotations

import json
import math
import os
import time
from dataclasses import dataclass, field, asdict
from typing import Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np

from pmagpy import pint_stats as ps

CITATION = ("Cych, B., Morzfeld, M., & Tauxe, L. (2021). Bias Corrected Estimation of "
            "Paleointensity (BiCEP): An improved methodology for obtaining paleointensity "
            "estimates. Geochemistry, Geophysics, Geosystems, 22, e2021GC009755.")
DOI = "10.1029/2021GC009755"

#: a specimen whose lowest remaining NRM is more than this fraction of the
#: initial NRM was not demagnetized far enough for the scaling to mean
#: anything, and is left out (Cych et al., 2021, section 2.2.1)
MAX_RESIDUAL_NRM = 0.25
#: the paper's prior range for the site intensity
B_SITE_RANGE = (0.0, 250.0)
#: the paper's preferred model: a half-normal prior on the specimen scatter
SIGMA_B_PRIOR_SD = 5.0
METHODS = ("stan", "mcmc", "bootstrap")
#: the default run: four chains of 2000 warm-up and 4000 kept iterations
DEFAULT_DRAWS = 4000
DEFAULT_WARMUP = 2000
DEFAULT_CHAINS = 4
#: convergence thresholds on B_site (see the module docstring)
R_HAT_MAX = 1.01
ESS_MIN = 400


# ---------------------------------------------------------------------------
# Inputs
# ---------------------------------------------------------------------------
@dataclass
class BicepSpecimen:
    """One specimen's scaled Arai plot, ready for the site fit."""
    name: str
    x: np.ndarray               # pTRM gained, scaled (see scale_arai)
    y: np.ndarray               # NRM remaining, scaled the same way
    blab: float                 # microtesla, times the specimen's correction factor
    k_prime: float = np.nan     # the curvature of the scaled data (starting value)
    b: float = np.nan           # the straight-line slope over the same points
    b_anc: float = np.nan       # |b| * blab, the straight-line estimate with the corrections
    included: bool = True
    note: str = ""
    correction: float = 1.0     # corrected / uncorrected straight-line intensity

    @property
    def n(self) -> int:
        return len(self.x)


def scale_arai(x: Sequence[float], y: Sequence[float]) -> Tuple[np.ndarray, np.ndarray, str]:
    """Scale an Arai plot the way BiCEP does, or say why it cannot be used.

    The pTRMs are scaled by the largest pTRM so that the fit does not depend
    on the laboratory field; the smallest pTRM and the smallest remaining NRM
    are subtracted so that a partially used plot still starts at the origin.
    A specimen whose remaining NRM never falls below a quarter of the initial
    NRM is rejected: the scaling assumes the NRM was essentially replaced.
    """
    x = np.asarray(x, dtype=float)
    y = np.asarray(y, dtype=float)
    if len(x) < 3:
        return x, y, "fewer than three Arai points"
    if y[0] <= 0:
        return x, y, "the NRM is zero"
    x_max = float(np.max(x))
    if x_max <= 0:
        return x, y, "no pTRM was gained"
    if float(np.min(y)) > MAX_RESIDUAL_NRM * float(y[0]):
        return x, y, (f"the remaining NRM never falls below "
                      f"{MAX_RESIDUAL_NRM:.0%} of the initial NRM")
    xs = (x - float(np.min(x))) / x_max
    ys = (y - float(np.min(y))) / x_max
    return xs, ys, ""


def prepare(specimens: Sequence[tuple]) -> List[BicepSpecimen]:
    """Build the site's specimen list from ``(name, x, y, blab_uT[, correction])`` tuples.

    ``correction`` is the specimen's total correction factor, the ratio of its
    corrected to its uncorrected intensity (anisotropy, cooling rate and
    non-linear TRM together; 1 when none applies). It scales the laboratory
    field, which is the same as dividing every pTRM by it, as the reference
    BiCEP_GUI does (``BiCEP_prep``: ``PTRM / NRM0 / total_correction``, with
    the NLT factor evaluated at the specimen's straight-line slope).
    """
    out = []
    for row in specimens:
        name, x, y, blab = row[:4]
        correction = float(row[4]) if len(row) > 4 else 1.0
        if not (np.isfinite(correction) and correction > 0):
            raise ValueError(f"{name}: the correction factor must be positive, not {correction}")
        xs, ys, problem = scale_arai(x, y)
        fit = ps.york_regression(xs, ys) if not problem else {}
        curv = ps.arai_curvature(xs, ys) if not problem else {"k": np.nan}
        b = fit.get("b", np.nan)
        field = float(blab) * correction
        out.append(BicepSpecimen(name=name, x=xs, y=ys, blab=field,
                                 k_prime=curv.get("k", np.nan), b=b,
                                 b_anc=abs(b) * field if np.isfinite(b) else np.nan,
                                 included=not problem, note=problem, correction=correction))
    return out


# ---------------------------------------------------------------------------
# The model
# ---------------------------------------------------------------------------
# Cych et al. (2021) reparameterise the circle after Chernov & Lesort (2005),
# because fitting (centre, radius) directly has several minima -- four even for
# a straight Arai plot, since a huge circle can sit on any side. Instead:
#
#   phi   the angle to the horizontal of the line from the origin to the centre
#   dist  the distance from the origin to where that line first meets the circle
#   k     the signed curvature, 1/radius, zero for a straight plot
#
# The centre is then at ``(dist + 1/k) * (cos phi, sin phi)``. This is worth the
# indirection twice over: the posterior becomes unimodal, and the specimen's
# intensity depends on phi alone while its curvature is k alone, so the two
# quantities the site model relates are separate parameters.

#: the widest curvature entertained, in the scaled coordinates (radius >= 1/5)
K_LIMIT = 5.0


def circle_centre(phi: float, dist: float, k: float) -> Tuple[float, float, float]:
    """Centre and radius of the circle described by (phi, dist, k)."""
    radius = np.inf if k == 0 else 1.0 / k
    offset = dist + (0.0 if k == 0 else 1.0 / k)
    return offset * math.cos(phi), offset * math.sin(phi), abs(radius)


def circle_intensity(phi: float, blab: float) -> float:
    """The paleointensity a fitted circle implies, in microtesla (equation 17).

    The Arai "slope" of a circular arc is the tangent to the circle where the
    line from the origin to the centre touches it, which is ``-1/tan(phi)``, so
    the intensity is ``B_lab / tan(phi)``. For a straight plot the circle edge
    *is* that tangent, and this reduces to the ordinary slope estimate.
    """
    t = math.tan(phi)
    if not np.isfinite(t) or t <= 0:
        return np.nan
    return blab / t


def circle_distances(x: np.ndarray, y: np.ndarray, phi: float, dist: float,
                     k: float) -> np.ndarray:
    """Perpendicular distance from each Arai point to the circle.

    Written so that ``k = 0`` is the straight-line limit rather than a
    division by zero: with ``u`` along the origin-to-centre direction and ``v``
    across it, the distance is ``(-2u + (u^2 + v^2) k) / (1 + s)`` where
    ``s = sqrt(1 - 2 u k + (u^2 + v^2) k^2)``, which tends to ``-u`` as k tends
    to zero.
    """
    c, s_ = math.cos(phi), math.sin(phi)
    u = x * c + y * s_ - dist
    v = -x * s_ + y * c
    q = u * u + v * v
    inside = 1.0 - 2.0 * u * k + q * k * k
    if np.any(inside < 0):
        return np.full(len(x), np.nan)
    root = np.sqrt(inside)
    return (-2.0 * u + q * k) / (1.0 + root)


@dataclass
class _Packed:
    """The parameter vector layout: phi, dist and k per specimen, then the site."""
    n: int

    @property
    def size(self) -> int:
        return 3 * self.n + 3

    def unpack(self, theta: np.ndarray):
        n = self.n
        return (theta[0:n], theta[n:2 * n], theta[2 * n:3 * n],
                theta[3 * n], theta[3 * n + 1], theta[3 * n + 2])


def log_posterior(theta: np.ndarray, specimens: Sequence[BicepSpecimen],
                  layout: _Packed, sigma_b_prior_sd: float = SIGMA_B_PRIOR_SD,
                  dist_max: Optional[np.ndarray] = None) -> float:
    """log p(parameters | Arai data), up to a constant.

    The per-specimen noise is integrated out analytically under the
    uninformative prior ``p(sigma) ~ 1/sigma`` (equation 8 of the paper), which
    leaves ``-n/2 log(sum of squared distances)`` per specimen and three
    parameters per specimen instead of four.
    """
    phi, dist, k, b_site, c, log_sigma_b = layout.unpack(theta)
    if not np.all(np.isfinite(theta)):
        return -np.inf
    if not (B_SITE_RANGE[0] <= b_site <= B_SITE_RANGE[1]):
        return -np.inf
    if np.any(phi <= 1e-6) or np.any(phi >= math.pi / 2 - 1e-6):
        return -np.inf
    if np.any(dist < 0) or np.any(np.abs(k) > K_LIMIT):
        return -np.inf
    if dist_max is not None and np.any(dist > dist_max):
        return -np.inf
    sigma_b = math.exp(log_sigma_b)
    total = 0.0
    predicted = np.empty(len(specimens))
    for j, spec in enumerate(specimens):
        d = circle_distances(spec.x, spec.y, phi[j], dist[j], k[j])
        if not np.all(np.isfinite(d)):
            return -np.inf
        sse = float(d @ d)
        if sse <= 0:
            sse = 1e-30
        total += -0.5 * spec.n * math.log(sse)
        value = circle_intensity(phi[j], spec.blab)
        if not np.isfinite(value):
            return -np.inf
        predicted[j] = value
    residual = predicted - (b_site + c * k)
    total += -0.5 * float(residual @ residual) / (sigma_b ** 2) - len(specimens) * log_sigma_b
    # half-normal prior on the specimen scatter, plus the log Jacobian of the
    # exponential transform; flat priors on phi, dist, k, c and B_site
    total += -0.5 * (sigma_b / sigma_b_prior_sd) ** 2 + log_sigma_b
    return total


def specimen_start(spec: BicepSpecimen) -> Tuple[float, float, float]:
    """A least-squares starting point for one specimen, as (phi, dist, k)."""
    curv = ps.arai_curvature(spec.x, spec.y)
    fit = ps.york_regression(spec.x, spec.y)
    slope = fit.get("b", -1.0)
    if not np.isfinite(slope) or slope >= 0:
        slope = -1.0
    phi = math.atan2(1.0, -slope)                 # tan(phi) = -1/slope
    phi = min(max(phi, 1e-3), math.pi / 2 - 1e-3)
    a, b, r = curv.get("a"), curv.get("b"), curv.get("r")
    if a is not None and np.isfinite(a) and np.isfinite(b) and np.isfinite(r) and r > 0:
        centre = math.hypot(a, b)
        k = curv["k"]
        if np.isfinite(k) and abs(k) < K_LIMIT:
            dist = max(centre - r, 0.0) if k > 0 else max(r - centre, 0.0)
            if np.isfinite(dist):
                return phi, float(dist), float(k)
    # a straight plot: the tangent line touches at the foot of the perpendicular
    y_int = fit.get("y_int", 1.0)
    dist = abs(y_int) * math.sin(phi) if np.isfinite(y_int) else 0.5
    return phi, float(dist), 0.0


def initial_guess(specimens: Sequence[BicepSpecimen]) -> np.ndarray:
    """Each specimen's own circle, then the site line through (k, B)."""
    n = len(specimens)
    theta = np.zeros(3 * n + 3)
    b_values, k_values = [], []
    for j, spec in enumerate(specimens):
        phi, dist, k = specimen_start(spec)
        theta[j], theta[n + j], theta[2 * n + j] = phi, dist, k
        value = circle_intensity(phi, spec.blab)
        if np.isfinite(value):
            b_values.append(value)
            k_values.append(k)
    if len(b_values) >= 2 and np.ptp(k_values) > 0:
        slope, intercept = np.polyfit(k_values, b_values, 1)
    else:
        slope = 0.0
        intercept = float(np.mean(b_values)) if b_values else 20.0
    theta[3 * n] = float(min(max(intercept, 1.0), B_SITE_RANGE[1] - 1.0))
    theta[3 * n + 1] = float(slope)
    theta[3 * n + 2] = math.log(max(float(np.std(b_values)) if len(b_values) > 1 else 2.0, 0.5))
    return theta


def distance_bounds(specimens: Sequence[BicepSpecimen]) -> np.ndarray:
    """An upper bound on ``dist`` per specimen, from the extent of its own data."""
    return np.array([2.0 * float(np.max(np.hypot(s.x, s.y))) + 1.0 for s in specimens])


# ---------------------------------------------------------------------------
# Results
# ---------------------------------------------------------------------------
@dataclass
class BicepResult:
    """A site's BiCEP posterior and its diagnostics."""
    site: str
    method: str
    specimens: List[str] = field(default_factory=list)
    excluded: Dict[str, str] = field(default_factory=dict)
    b_site: float = np.nan
    ci_low: float = np.nan
    ci_high: float = np.nan
    slope: float = np.nan
    sigma_b: float = np.nan
    samples: Optional[np.ndarray] = None          # posterior draws of B_site
    slope_samples: Optional[np.ndarray] = None
    specimen_k: Dict[str, float] = field(default_factory=dict)
    specimen_b: Dict[str, float] = field(default_factory=dict)
    r_hat: float = np.nan
    ess: float = np.nan
    divergences: int = 0
    n_draws: int = 0
    seed: int = 0
    seconds: float = 0.0
    warnings: List[str] = field(default_factory=list)
    ppc: Dict[str, float] = field(default_factory=dict)
    corrections: Dict[str, float] = field(default_factory=dict)   # specimen -> factor applied

    @property
    def converged(self) -> bool:
        """Split R-hat of B_site below R_HAT_MAX, its ESS at least ESS_MIN, no divergences."""
        return (np.isfinite(self.r_hat) and self.r_hat < R_HAT_MAX
                and np.isfinite(self.ess) and self.ess >= ESS_MIN and self.divergences == 0)

    def convergence_message(self) -> str:
        """A plain statement when the run has not converged; "" when it has.

        The bootstrap is not a Markov chain and has no convergence to report.
        """
        if self.method == "bootstrap" or self.converged:
            return ""
        if not (np.isfinite(self.r_hat) and np.isfinite(self.ess)):
            return "not converged: too few draws to judge; run longer"
        message = (f"not converged: R-hat {self.r_hat:.3f} (needs < {R_HAT_MAX}), "
                   f"ESS {self.ess:.0f} (needs ≥ {ESS_MIN})")
        if self.divergences:
            message += f", {self.divergences} divergent transitions"
        return message + "; run longer"

    def summary(self) -> str:
        if not np.isfinite(self.b_site):
            return f"{self.site}: no result"
        return (f"{self.site}: {self.b_site:.1f} µT "
                f"[{self.ci_low:.1f}, {self.ci_high:.1f}] (95% credible), "
                f"N = {len(self.specimens)}")

    def methods_block(self) -> str:
        """A paragraph to paste into a methods section, with the citation."""
        sampler = {"stan": "Hamiltonian Monte Carlo in Stan (cmdstanpy; experimental)",
                   "mcmc": "an adaptive Metropolis-within-Gibbs sampler",
                   "bootstrap": "a weighted linear fit with a bootstrap interval "
                                "(an approximation, not the BiCEP posterior)"}[self.method]
        return (f"Site {self.site} paleointensity was estimated with the Bias Corrected "
                f"Estimation of Paleointensity (BiCEP) method of Cych et al. (2021), as "
                f"implemented in PmagPy Intensity, using {len(self.specimens)} specimens and "
                f"{sampler} ({self.n_draws} posterior draws, seed {self.seed}). "
                + self.corrections_sentence() +
                f"The site estimate is {self.b_site:.1f} µT with a 95% credible interval of "
                f"{self.ci_low:.1f}–{self.ci_high:.1f} µT"
                + (f" (R-hat {self.r_hat:.3f}, effective sample size {self.ess:.0f}, "
                   f"{self.divergences} divergent transitions)." if self.method != "bootstrap"
                   else ".")
                + f"\n\n{CITATION} https://doi.org/{DOI}")

    def corrections_sentence(self) -> str:
        """What the estimate includes of the specimens' corrections, for the methods paragraph."""
        corrected = [v for v in self.corrections.values() if abs(v - 1.0) > 1e-12]
        if not corrected:
            return "No specimen needed an anisotropy, cooling-rate or non-linear TRM correction. "
        return (f"The anisotropy, cooling-rate and non-linear TRM corrections of {len(corrected)} of "
                f"the {len(self.corrections)} specimens were included by dividing each pTRM by the "
                f"specimen's total correction factor (its corrected over its uncorrected intensity; "
                f"{min(corrected):.3f}–{max(corrected):.3f}), as in BiCEP_GUI. ")

    def to_dict(self) -> dict:
        out = {k: v for k, v in asdict(self).items() if k not in ("samples", "slope_samples")}
        out["samples"] = None if self.samples is None else [float(v) for v in self.samples]
        out["slope_samples"] = None if self.slope_samples is None else \
            [float(v) for v in self.slope_samples]
        return out


# ---------------------------------------------------------------------------
# Availability of the optional sampler
# ---------------------------------------------------------------------------
def stan_status() -> dict:
    """Whether the Stan sampler can run here, and what to do if it cannot."""
    try:
        import cmdstanpy
    except ImportError:
        return {"available": False, "reason": "cmdstanpy is not installed",
                "hint": "pip install cmdstanpy, then python -m cmdstanpy.install_cmdstan",
                "cmdstan": None, "version": None}
    try:
        path = cmdstanpy.cmdstan_path()
    except Exception as exc:
        return {"available": False, "reason": f"CmdStan is not installed ({exc})",
                "hint": "python -m cmdstanpy.install_cmdstan", "cmdstan": None,
                "version": getattr(cmdstanpy, "__version__", None)}
    return {"available": True, "reason": "", "hint": "", "cmdstan": path,
            "version": getattr(cmdstanpy, "__version__", None)}


#: EXPERIMENTAL Stan program: a different model from :func:`log_posterior` (chord
#: rather than tangent intensity, different priors); see :func:`_run_stan`
STAN_MODEL = """
// BiCEP (Cych, Morzfeld & Tauxe, 2021, doi:10.1029/2021GC009755).
// One circle per specimen fitted to its scaled Arai plot, with the intensity
// each circle implies constrained to be linear in that circle's curvature.
data {
  int<lower=1> S;                 // specimens
  int<lower=1> N;                 // Arai points, all specimens together
  array[N] int<lower=1, upper=S> spec;
  vector[N] x;
  vector[N] y;
  vector<lower=0>[S] blab;        // microtesla
  vector[S] x_mid;                // centroid of each specimen's scaled Arai plot
  vector[S] y_mid;
  real<lower=0> sigma_b_prior_sd;
  real<lower=0> b_site_max;
}
parameters {
  vector[S] x_c;
  vector[S] y_c;
  vector<lower=0>[S] radius;
  vector<lower=0>[S] sigma;
  real<lower=0, upper=b_site_max> b_site;
  real slope;
  real<lower=0> sigma_b;
}
transformed parameters {
  vector[S] k;
  vector[S] b_spec;
  for (s in 1:S) {
    real rr = radius[s] * radius[s];
    real dy = sqrt(fmax(rr - x_c[s] * x_c[s], 1e-12));
    real dx = sqrt(fmax(rr - y_c[s] * y_c[s], 1e-12));
    // the intersection on the same side as the data is the one the plot uses
    real y0 = y_c[s] > y_mid[s] ? y_c[s] - dy : y_c[s] + dy;
    real x0 = x_c[s] > x_mid[s] ? x_c[s] - dx : x_c[s] + dx;
    b_spec[s] = blab[s] * y0 / fmax(x0, 1e-9);
    // Paterson (2011) signs the curvature by where the centre lies
    k[s] = (x_c[s] <= x_mid[s] && y_c[s] <= y_mid[s]) ? -inv(radius[s]) : inv(radius[s]);
  }
}
model {
  for (n in 1:N) {
    real d = sqrt(square(x[n] - x_c[spec[n]]) + square(y[n] - y_c[spec[n]])) - radius[spec[n]];
    d ~ normal(0, sigma[spec[n]]);
  }
  sigma_b ~ normal(0, sigma_b_prior_sd);      // half-normal through the constraint
  b_spec ~ normal(b_site + slope * k, sigma_b);
}
"""


# ---------------------------------------------------------------------------
# Samplers
# ---------------------------------------------------------------------------
def run(specimens: Sequence[BicepSpecimen], site: str = "", method: str = "auto",
        draws: int = DEFAULT_DRAWS, warmup: int = DEFAULT_WARMUP, chains: int = DEFAULT_CHAINS,
        seed: int = 20210,
        sigma_b_prior_sd: float = SIGMA_B_PRIOR_SD, progress: Optional[Callable] = None,
        cancel: Optional[Callable[[], bool]] = None) -> BicepResult:
    """Estimate a site's paleointensity with BiCEP.

    Args:
        specimens: from :func:`prepare`; those with ``included`` False are skipped.
        method: ``'auto'`` (the built-in sampler, ``'mcmc'``, everywhere),
            ``'mcmc'``, ``'bootstrap'``, or ``'stan'`` (experimental, a
            different model: see :data:`STAN_MODEL`).
        seed: fixes the draws, so a run is reproducible and a test is stable.
        progress: called as ``progress(fraction, message)``.
        cancel: polled during sampling; return True to stop and report partial
            draws rather than leaving the interface stuck.
    """
    used = [s for s in specimens if s.included and s.n >= 3]
    excluded = {s.name: (s.note or "excluded by the analyst")
                for s in specimens if s not in used}
    result = BicepResult(site=site, method=method, specimens=[s.name for s in used],
                         excluded=excluded, seed=seed,
                         corrections={s.name: float(s.correction) for s in used})
    if len(used) < 2:
        result.warnings.append("BiCEP needs at least two specimens; "
                               f"{len(used)} are available")
        result.method = method if method != "auto" else "bootstrap"
        return result
    if method == "auto":
        # the built-in sampler everywhere, so that an installation with Stan
        # and the browser give the same numbers
        method = "mcmc"
    result.method = method
    started = time.time()
    if method == "stan":
        _run_stan(used, result, draws, warmup, chains, seed, sigma_b_prior_sd, progress)
    elif method == "mcmc":
        _run_mcmc(used, result, draws, warmup, chains, seed, sigma_b_prior_sd,
                  progress, cancel)
    elif method == "bootstrap":
        _run_bootstrap(used, result, draws, seed)
    else:
        raise ValueError(f"unknown BiCEP method {method!r}; choose one of {METHODS}")
    result.seconds = time.time() - started
    return result


def _summarise(result: BicepResult, samples: np.ndarray, slope: np.ndarray,
               chains: Optional[np.ndarray] = None) -> None:
    result.samples = samples
    result.slope_samples = slope
    result.n_draws = len(samples)
    if len(samples) == 0:
        return
    result.b_site = float(np.median(samples))
    result.ci_low, result.ci_high = [float(v) for v in np.percentile(samples, [2.5, 97.5])]
    result.slope = float(np.median(slope))
    if chains is not None and chains.ndim == 2 and chains.shape[0] > 1:
        result.r_hat = float(split_r_hat(chains))
        result.ess = float(effective_sample_size(split_chains(chains)))


class _StackedArai:
    """Every specimen's scaled Arai points in one array, so that the circle fit of
    all of them is evaluated in a single numpy pass rather than one call each."""

    def __init__(self, specimens: Sequence[BicepSpecimen]):
        self.n = len(specimens)
        self.x = np.concatenate([s.x for s in specimens])
        self.y = np.concatenate([s.y for s in specimens])
        self.index = np.concatenate([np.full(s.n, j) for j, s in enumerate(specimens)])
        self.n_points = np.array([s.n for s in specimens], dtype=float)

    def residuals(self, phi, dist, k) -> np.ndarray:
        """Distance of every point to its specimen's circle (see :func:`circle_distances`),
        with NaN where the circle is undefined."""
        p, d, kk = phi[self.index], dist[self.index], k[self.index]
        cos_p, sin_p = np.cos(p), np.sin(p)
        u = self.x * cos_p + self.y * sin_p - d
        v = -self.x * sin_p + self.y * cos_p
        q = u * u + v * v
        inside = 1.0 - 2.0 * u * kk + q * kk * kk
        root = np.sqrt(np.where(inside >= 0, inside, np.nan))
        return (-2.0 * u + q * kk) / (1.0 + root)

    def log_likelihood(self, phi, dist, k) -> np.ndarray:
        """``-n/2 log(SSE)`` per specimen (equation 8, sigma integrated out); -inf
        where the circle is undefined."""
        r = self.residuals(phi, dist, k)
        bad = np.bincount(self.index, weights=np.isnan(r).astype(float), minlength=self.n) > 0
        sse = np.bincount(self.index, weights=np.nan_to_num(r) ** 2, minlength=self.n)
        out = -0.5 * self.n_points * np.log(np.maximum(sse, 1e-30))
        out[bad] = -np.inf
        return out


#: curvatures at which each specimen's likelihood ridge is tabulated
_RIDGE_GRID = np.linspace(-K_LIMIT, K_LIMIT, 201)


def _likelihood_ridge(arai: _StackedArai, phi0: np.ndarray, dist0: np.ndarray,
                      dist_max: np.ndarray, iterations: int = 8) -> Tuple[np.ndarray, np.ndarray]:
    """Each specimen's least-squares (phi, dist) at every curvature of ``_RIDGE_GRID``.

    A specimen whose Arai plot is short or nearly straight constrains its
    curvature only loosely, and as k changes the best phi and dist change with
    it along a curved ridge. A random walk in (phi, dist, k) then has to take
    tiny steps. The sampler instead moves in (phi - phi*(k), dist - dist*(k), k),
    a shear with a unit Jacobian, so the posterior is the same and any smooth
    phi*(k), dist*(k) would do; the closer they follow the ridge, the straighter
    the posterior is in the new coordinates. Gauss-Newton, warm-started from the
    neighbouring curvature, all specimens at once.
    """
    n, grid = arai.n, _RIDGE_GRID
    phis, dists = np.empty((n, len(grid))), np.empty((n, len(grid)))
    centre = int(np.argmin(np.abs(grid)))
    h = 1e-6
    for g in list(range(centre, len(grid))) + list(range(centre - 1, -1, -1)):
        if g == centre:
            phi, dist = phi0.copy(), dist0.copy()
        else:
            near = g - 1 if g > centre else g + 1
            phi, dist = phis[:, near].copy(), dists[:, near].copy()
        k = np.full(n, grid[g])
        for _ in range(iterations):
            r = np.nan_to_num(arai.residuals(phi, dist, k))
            jp = (np.nan_to_num(arai.residuals(phi + h, dist, k)) - r) / h
            jd = (np.nan_to_num(arai.residuals(phi, dist + h, k)) - r) / h
            a11 = np.bincount(arai.index, jp * jp, n)
            a12 = np.bincount(arai.index, jp * jd, n)
            a22 = np.bincount(arai.index, jd * jd, n)
            g1 = np.bincount(arai.index, jp * r, n)
            g2 = np.bincount(arai.index, jd * r, n)
            det = a11 * a22 - a12 * a12
            det = np.where(np.abs(det) > 1e-18, det, np.inf)
            phi = np.clip(phi + np.clip(-(a22 * g1 - a12 * g2) / det, -0.1, 0.1),
                          1e-3, math.pi / 2 - 1e-3)
            dist = np.clip(dist + np.clip(-(a11 * g2 - a12 * g1) / det, -0.1, 0.1), 0.0, dist_max)
        phis[:, g], dists[:, g] = phi, dist
    return phis, dists


def _on_ridge(phi_table: np.ndarray, dist_table: np.ndarray, k: np.ndarray):
    """phi*(k) and dist*(k) of every specimen, interpolated linearly in its table."""
    grid = _RIDGE_GRID
    step = grid[1] - grid[0]
    position = np.clip((np.clip(k, grid[0], grid[-1]) - grid[0]) / step, 0.0, len(grid) - 1 - 1e-9)
    lower = position.astype(int)
    weight = position - lower
    rows = np.arange(len(k))
    return (phi_table[rows, lower] * (1 - weight) + phi_table[rows, lower + 1] * weight,
            dist_table[rows, lower] * (1 - weight) + dist_table[rows, lower + 1] * weight)


def _line_marginal(sums, sigma_b: float) -> float:
    """log of the site-line likelihood integrated over (B_site, slope).

    ``sums`` = (n, sum k, sum k^2, sum B, sum B k, sum B^2) of the specimens. With a
    flat prior on the slope and a uniform one on B_site over B_SITE_RANGE, the
    integral of prod_j Normal(B_j; B_site + c k_j, sigma_B) is, up to factors that do
    not depend on the specimens, ``|X'X|^-1/2 exp(-RSS / 2 sigma_B^2)`` times the
    probability that the Gaussian conditional of B_site falls inside its range.
    """
    s0, s1, s2, t0, t1, u = sums
    det = s0 * s2 - s1 * s1
    if det <= 1e-12:
        return -math.inf
    rss = max(u - (s2 * t0 * t0 - 2.0 * s1 * t0 * t1 + s0 * t1 * t1) / det, 0.0)
    mean = (s2 * t0 - s1 * t1) / det
    spread = sigma_b * math.sqrt(2.0 * s2 / det)
    mass = 0.5 * (math.erf((B_SITE_RANGE[1] - mean) / spread) - math.erf((B_SITE_RANGE[0] - mean) / spread))
    if mass <= 0:
        return -math.inf
    return -0.5 * rss / sigma_b ** 2 - 0.5 * math.log(det) + math.log(mass)


def _warmup_windows(warmup: int) -> set:
    """Iterations at which the proposal covariances are re-estimated: doubling windows."""
    out, width, end = set(), 75, 75
    while end + width < warmup - 50:
        out.add(end + width)
        end += width
        width *= 2
    return out


def _run_mcmc(specimens, result, draws, warmup, chains, seed, sigma_b_prior_sd,
              progress, cancel) -> None:
    """Adaptive Metropolis-within-Gibbs over the BiCEP posterior, in numpy.

    Each iteration has five moves, every one of which leaves the posterior of
    :func:`log_posterior` unchanged:

    1. **Every specimen's circle at once.** Given the site line and sigma_B the
       specimens are independent, so all of them take a Metropolis step together,
       in the sheared coordinates of :func:`_likelihood_ridge`, with a 3 x 3
       proposal covariance per specimen learnt during warm-up.
    2. **Each specimen's curvature with the site line integrated out**
       (:func:`_line_marginal`): a step along the specimen's ridge, accepted
       against the marginal, so that a specimen and the line it helps set can
       move together. This is what lets a loosely curved specimen change sides.
    3. **The site line** (B_site, slope) from its exact conditional.
    4. **sigma_B**, a few one-dimensional Metropolis steps.
    5. **Non-centred moves** that change sigma_B, B_site or the slope together
       with every specimen's intensity so that the standardised residuals are
       kept, with the Jacobian of the change; without them a site whose
       specimens agree closely sits in the narrow neck of the sigma_B funnel.

    Moves 1, 2 and 5 adapt their step sizes during warm-up only; the draws come
    from a fixed kernel. Chains differ only by their seeds and starting jitter.
    """
    layout = _Packed(len(specimens))
    n = layout.n
    dist_max = distance_bounds(specimens)
    start = initial_guess(specimens)
    arai = _StackedArai(specimens)
    blab = np.array([s.blab for s in specimens], dtype=float)
    half_pi = math.pi / 2
    phi_ridge, dist_ridge = _likelihood_ridge(arai, np.clip(start[0:n], 1e-3, half_pi - 1e-3),
                                              np.clip(start[n:2 * n], 0.0, dist_max), dist_max)
    windows = _warmup_windows(warmup)
    n_chains = max(chains, 1)
    n_iter = warmup + draws
    site_chains, slope_chains, kept = [], [], []
    accepted_total = attempted_total = 0

    for chain in range(n_chains):
        rng = np.random.default_rng(seed + 1013 * chain)
        theta = start.copy()
        if chain:
            theta[0:n] += rng.normal(0, 0.02, n)
            theta[2 * n:3 * n] += rng.normal(0, 0.03, n)
            theta[3 * n] = float(min(max(theta[3 * n] + rng.normal(0, 3.0), 1.0),
                                     B_SITE_RANGE[1] - 1.0))
        phi = np.clip(theta[0:n], 1e-3, half_pi - 1e-3)
        dist = np.clip(theta[n:2 * n], 0.0, dist_max)
        k = np.clip(theta[2 * n:3 * n], -K_LIMIT, K_LIMIT)
        b_site, slope, log_sigma_b = theta[3 * n], theta[3 * n + 1], theta[3 * n + 2]
        like = arai.log_likelihood(phi, dist, k)
        b_spec = blab / np.tan(phi)
        chol = np.tile(np.diag([0.01, 0.01, 0.01]), (n, 1, 1))
        log_scale = np.zeros(n)
        log_k_step = np.full(n, math.log(0.1))
        joint_step = {"scale": 0.3, "shift": 1.0, "tilt": 5.0}
        history = []
        this_site, this_slope = [], []
        cancelled = False
        for it in range(n_iter):
            if cancel is not None and cancel():
                result.warnings.append(
                    f"cancelled during chain {chain + 1} after {it} of {n_iter} steps")
                cancelled = True
                break
            sigma_b = math.exp(log_sigma_b)
            adapting = it < warmup
            rate = 1.0 / math.sqrt(it + 10)

            # 1. every specimen's circle, in the sheared coordinates
            ridge_phi, ridge_dist = _on_ridge(phi_ridge, dist_ridge, k)
            step = np.exp(log_scale)[:, None] * np.einsum("nij,nj->ni", chol, rng.normal(size=(n, 3)))
            k_new = k + step[:, 2]
            new_ridge_phi, new_ridge_dist = _on_ridge(phi_ridge, dist_ridge, k_new)
            phi_new = new_ridge_phi + (phi - ridge_phi) + step[:, 0]
            dist_new = new_ridge_dist + (dist - ridge_dist) + step[:, 1]
            valid = ((phi_new > 0) & (phi_new < half_pi) & (dist_new >= 0) & (dist_new <= dist_max)
                     & (np.abs(k_new) <= K_LIMIT))
            phi_try = np.where(valid, phi_new, phi)
            like_new = arai.log_likelihood(phi_try, np.where(valid, dist_new, dist),
                                           np.where(valid, k_new, k))
            b_new = blab / np.tan(phi_try)
            current = like - 0.5 * ((b_spec - b_site - slope * k) / sigma_b) ** 2
            trial = like_new - 0.5 * ((b_new - b_site - slope * k_new) / sigma_b) ** 2
            take = valid & np.isfinite(trial) & (np.log(rng.random(n)) < trial - current)
            phi = np.where(take, phi_new, phi)
            dist = np.where(take, dist_new, dist)
            k = np.where(take, k_new, k)
            like = np.where(take, like_new, like)
            b_spec = np.where(take, b_new, b_spec)
            accepted_total += int(take.sum())
            attempted_total += n
            if adapting:
                log_scale += (take.astype(float) - 0.3) * rate

            # 2. each specimen's curvature along its ridge, the site line integrated out
            ridge_phi, ridge_dist = _on_ridge(phi_ridge, dist_ridge, k)
            k_new = k + np.exp(log_k_step) * rng.normal(size=n)
            new_ridge_phi, new_ridge_dist = _on_ridge(phi_ridge, dist_ridge, k_new)
            phi_new = new_ridge_phi + (phi - ridge_phi)
            dist_new = new_ridge_dist + (dist - ridge_dist)
            valid = ((phi_new > 0) & (phi_new < half_pi) & (dist_new >= 0) & (dist_new <= dist_max)
                     & (np.abs(k_new) <= K_LIMIT))
            phi_try = np.where(valid, phi_new, phi)
            like_new = arai.log_likelihood(phi_try, np.where(valid, dist_new, dist),
                                           np.where(valid, k_new, k))
            b_new = blab / np.tan(phi_try)
            sums = [float(n), float(k.sum()), float(k @ k), float(b_spec.sum()),
                    float(b_spec @ k), float(b_spec @ b_spec)]
            marginal = _line_marginal(sums, sigma_b)
            log_u = np.log(rng.random(n))
            for j in range(n):
                took = False
                if valid[j] and np.isfinite(like_new[j]):
                    k_old, b_old, k_j, b_j = k[j], b_spec[j], k_new[j], b_new[j]
                    trial_sums = [sums[0], sums[1] - k_old + k_j, sums[2] - k_old * k_old + k_j * k_j,
                                  sums[3] - b_old + b_j, sums[4] - b_old * k_old + b_j * k_j,
                                  sums[5] - b_old * b_old + b_j * b_j]
                    trial_marginal = _line_marginal(trial_sums, sigma_b)
                    if log_u[j] < like_new[j] - like[j] + trial_marginal - marginal:
                        phi[j], dist[j], k[j] = phi_new[j], dist_new[j], k_j
                        like[j], b_spec[j] = like_new[j], b_j
                        sums, marginal, took = trial_sums, trial_marginal, True
                if adapting:
                    log_k_step[j] += ((1.0 if took else 0.0) - 0.4) * rate

            # 3. the site line, and 4. the specimen scatter
            b_site, slope = _draw_site_line(b_spec, k, sigma_b, rng)
            for _ in range(5):
                log_sigma_b = _draw_log_sigma_b(b_spec, k, b_site, slope, log_sigma_b,
                                                sigma_b_prior_sd, rng)

            # 5. non-centred moves of the site together with the specimens
            for kind in ("scale", "shift", "tilt"):
                eps = rng.normal(0, joint_step[kind])
                line = b_site + slope * k
                if kind == "scale":
                    b_try = line + math.exp(eps) * (b_spec - line)
                elif kind == "shift":
                    b_try = b_spec + eps
                else:
                    b_try = b_spec + eps * k
                took = False
                if np.all(b_try > 0) and (kind != "shift" or
                                          B_SITE_RANGE[0] <= b_site + eps <= B_SITE_RANGE[1]):
                    phi_try = np.arctan(blab / b_try)
                    like_try = arai.log_likelihood(phi_try, dist, k)
                    if np.all(np.isfinite(like_try)):
                        # the B -> phi Jacobian of every specimen; for "scale" the
                        # residuals' own factor cancels sigma_B^-n
                        delta = (float(np.sum(like_try - like))
                                 + 2.0 * float(np.sum(np.log(np.sin(phi_try) / np.sin(phi)))))
                        if kind == "scale":
                            sigma_new = math.exp(log_sigma_b + eps)
                            delta += (-0.5 * (sigma_new / sigma_b_prior_sd) ** 2
                                      + 0.5 * (math.exp(log_sigma_b) / sigma_b_prior_sd) ** 2 + eps)
                        if math.log(rng.random()) < delta:
                            phi, b_spec, like = phi_try, b_try, like_try
                            if kind == "scale":
                                log_sigma_b += eps
                            elif kind == "shift":
                                b_site += eps
                            else:
                                slope += eps
                            took = True
                if adapting:
                    joint_step[kind] *= math.exp(((1.0 if took else 0.0) - 0.4) * rate)

            if adapting:
                ridge_phi, ridge_dist = _on_ridge(phi_ridge, dist_ridge, k)
                history.append(np.stack([phi - ridge_phi, dist - ridge_dist, k], axis=1))
                if it in windows:
                    recent = np.array(history[len(history) // 2:])        # (draws, n, 3)
                    m = len(recent)
                    if m > 20:
                        for j in range(n):
                            cov = np.cov(recent[:, j, :].T)
                            cov = (m / (m + 5.0)) * cov + 1e-8 * (5.0 / (m + 5.0)) * np.eye(3)
                            try:
                                chol[j] = np.linalg.cholesky(cov) * (2.38 / math.sqrt(3))
                                log_scale[j] = 0.0
                            except np.linalg.LinAlgError:
                                pass
                    history = []
            else:
                this_site.append(float(b_site))
                this_slope.append(float(slope))
                if len(kept) < 4000:
                    kept.append(np.concatenate([phi, dist, k, [b_site, slope, log_sigma_b]]))
            if progress is not None and it % 50 == 0:
                done = (chain * n_iter + it + 1) / (n_chains * n_iter)
                progress(done, f"chain {chain + 1}/{n_chains}, step {it + 1}/{n_iter}")
        site_chains.append(this_site)
        slope_chains.append(this_slope)
        if cancelled:
            break

    length = min((len(c) for c in site_chains if c), default=0)
    grouped = np.array([c[:length] for c in site_chains if c]) if length > 8 else None
    site_draws = np.concatenate([c for c in site_chains if c]) if length else np.array([])
    slope_draws = np.concatenate([c for c in slope_chains if c]) if length else np.array([])
    _summarise(result, site_draws, slope_draws, grouped)
    if attempted_total:
        acceptance = accepted_total / attempted_total
        if acceptance < 0.05 or acceptance > 0.9:
            result.warnings.append(f"the specimen acceptance rate was {acceptance:.0%}, "
                                   f"which suggests the chain did not move freely")
    if kept:
        _finish(result, specimens, kept, layout)


def _draw_site_line(b_spec: np.ndarray, k: np.ndarray, sigma_b: float, rng) -> Tuple[float, float]:
    """Draw (B_site, slope) from their exact conditional: a linear regression.

    The flat prior on B_site is truncated to B_SITE_RANGE, so the draw is
    repeated until it falls inside (it almost always does at once).
    """
    s0, s1, s2 = float(len(k)), float(k.sum()), float(k @ k)
    det = s0 * s2 - s1 * s1
    if det <= 1e-12:
        mean_b = float(np.mean(b_spec))
        return float(min(max(mean_b + rng.normal(0, sigma_b / math.sqrt(s0)), B_SITE_RANGE[0]),
                         B_SITE_RANGE[1])), 0.0
    t0, t1 = float(b_spec.sum()), float(b_spec @ k)
    mean = np.array([(s2 * t0 - s1 * t1) / det, (s0 * t1 - s1 * t0) / det])
    # Cholesky factor of sigma_b^2 (X'X)^-1 = sigma_b^2 / det [[s2, -s1], [-s1, s0]]
    l11 = math.sqrt(s2 / det)
    l21 = -s1 / det / l11
    l22 = math.sqrt(max(s0 / det - l21 * l21, 0.0))
    for _ in range(20):
        z1, z2 = rng.normal(size=2)
        b_site = mean[0] + sigma_b * l11 * z1
        if B_SITE_RANGE[0] <= b_site <= B_SITE_RANGE[1]:
            return float(b_site), float(mean[1] + sigma_b * (l21 * z1 + l22 * z2))
    return float(min(max(mean[0], B_SITE_RANGE[0]), B_SITE_RANGE[1])), float(mean[1])


def _draw_log_sigma_b(b_spec, k, b_site, slope, log_sigma_b, prior_sd, rng) -> float:
    """A one-dimensional Metropolis step on the specimen scatter."""
    residual = b_spec - (b_site + slope * k)

    def logp(value):
        sigma = math.exp(value)
        return (-0.5 * float(residual @ residual) / sigma ** 2 - len(residual) * value
                - 0.5 * (sigma / prior_sd) ** 2 + value)
    proposal = log_sigma_b + rng.normal(0, 0.2)
    if math.log(rng.random()) < logp(proposal) - logp(log_sigma_b):
        return float(proposal)
    return float(log_sigma_b)


def _run_stan(specimens, result, draws, warmup, chains, seed, sigma_b_prior_sd, progress) -> None:
    """EXPERIMENTAL: sample :data:`STAN_MODEL` with cmdstanpy.

    Not the posterior of :func:`log_posterior`, which the built-in sampler and
    the reference BiCEP_GUI use. Each specimen's intensity is taken from the
    chord between its circle's axis crossings, ``blab * y0 / x0``, instead of the
    tangent where the line from the origin to the centre meets the circle
    (``blab / tan(phi)``); on noise-free synthetic arcs the chord is 10-14 %
    above the tangent at k' near 0.2 (science review of 12/16/2026, F9). The
    priors differ too: an explicit noise per specimen with a flat prior, and a
    flat prior on the slope where BiCEP_GUI uses Cauchy(0, 20). Run only when
    asked for by name; never by 'auto'.
    """
    status = stan_status()
    if not status["available"]:
        result.warnings.append(f"Stan is not available: {status['reason']}. {status['hint']}")
        return
    import cmdstanpy
    import tempfile
    if progress is not None:
        progress(0.05, "compiling the Stan model")
    model = _compiled_model()
    x = np.concatenate([s.x for s in specimens])
    y = np.concatenate([s.y for s in specimens])
    index = np.concatenate([np.full(s.n, j + 1) for j, s in enumerate(specimens)])
    data = {"S": len(specimens), "N": len(x), "spec": index.tolist(),
            "x": x.tolist(), "y": y.tolist(), "blab": [s.blab for s in specimens],
            "x_mid": [float(np.mean(s.x)) for s in specimens],
            "y_mid": [float(np.mean(s.y)) for s in specimens],
            "sigma_b_prior_sd": sigma_b_prior_sd, "b_site_max": B_SITE_RANGE[1]}
    if progress is not None:
        progress(0.2, "sampling")
    with tempfile.TemporaryDirectory() as tmp:
        fit = model.sample(data=data, chains=chains, iter_warmup=warmup, iter_sampling=draws,
                           seed=seed, output_dir=tmp, show_progress=False, show_console=False)
        site = fit.stan_variable("b_site")
        slope = fit.stan_variable("slope")
        per_chain = np.asarray(site).reshape(chains, -1)
        _summarise(result, np.asarray(site), np.asarray(slope), per_chain)
        try:
            summary = fit.summary()
            result.r_hat = float(summary.loc["b_site", "R_hat"])
            result.ess = float(summary.loc["b_site", "ESS_bulk"])
        except Exception:
            pass
        try:
            result.divergences = int(sum(fit.method_variables()["divergent__"].sum(axis=0)))
        except Exception:
            result.divergences = 0
        try:
            k = np.asarray(fit.stan_variable("k"))
            b = np.asarray(fit.stan_variable("b_spec"))
            for j, spec in enumerate(specimens):
                result.specimen_k[spec.name] = float(np.median(k[:, j]))
                result.specimen_b[spec.name] = float(np.median(b[:, j]))
        except Exception:
            pass
    _posterior_predictive(result, specimens)


_MODEL_CACHE: dict = {}


def model_path() -> str:
    """Where the Stan program is written so that CmdStan can compile it once.

    Kept beside the installed package so that an installed copy works offline;
    falls back to the user's cache directory when the package is read-only.
    """
    here = os.path.join(os.path.dirname(os.path.abspath(__file__)), "stan")
    for base in (here, os.path.join(os.path.expanduser("~"), ".pmagpy", "stan")):
        try:
            os.makedirs(base, exist_ok=True)
            path = os.path.join(base, "bicep.stan")
            if not os.path.exists(path) or open(path).read() != STAN_MODEL:
                with open(path, "w") as fh:
                    fh.write(STAN_MODEL)
            return path
        except OSError:
            continue
    raise OSError("nowhere writable to put the Stan model")


def _compiled_model():
    import cmdstanpy
    path = model_path()
    if path not in _MODEL_CACHE:
        _MODEL_CACHE[path] = cmdstanpy.CmdStanModel(stan_file=path)
    return _MODEL_CACHE[path]


def compile_model() -> str:
    """Compile the Stan model now, so that the first analysis does not wait.

    Returns the path to the compiled executable; raises if Stan is missing.
    """
    model = _compiled_model()
    model.compile()
    return str(model.exe_file)


def _run_bootstrap(specimens, result, draws, seed) -> None:
    """A weighted line through (k, B), resampled. Not the BiCEP posterior."""
    rng = np.random.default_rng(seed)
    k = np.array([s.k_prime for s in specimens], dtype=float)
    b = np.array([s.b_anc for s in specimens], dtype=float)
    good = np.isfinite(k) & np.isfinite(b)
    k, b = k[good], b[good]
    names = [s.name for s, g in zip(specimens, good) if g]
    result.specimen_k = dict(zip(names, map(float, k)))
    result.specimen_b = dict(zip(names, map(float, b)))
    if len(k) < 2:
        result.warnings.append("too few specimens with a finite curvature")
        return
    intercepts, slopes = [], []
    for _ in range(max(draws, 200)):
        pick = rng.integers(0, len(k), len(k))
        if np.ptp(k[pick]) == 0:
            intercepts.append(float(np.mean(b[pick])))
            slopes.append(0.0)
            continue
        slope, intercept = np.polyfit(k[pick], b[pick], 1)
        intercepts.append(float(intercept))
        slopes.append(float(slope))
    _summarise(result, np.asarray(intercepts), np.asarray(slopes))
    result.warnings.append("the bootstrap option is a fast approximation, not the BiCEP "
                           "posterior; report a run of the built-in sampler")
    _posterior_predictive(result, specimens)


def _finish(result: BicepResult, specimens, draws, layout) -> None:
    """Record each specimen's posterior median curvature and intensity."""
    draws = np.asarray(draws)
    phi = draws[:, 0:layout.n]
    k = draws[:, 2 * layout.n:3 * layout.n]
    for j, spec in enumerate(specimens):
        values = [circle_intensity(phi[w, j], spec.blab) for w in range(len(draws))]
        values = [v for v in values if np.isfinite(v)]
        if values:
            result.specimen_b[spec.name] = float(np.median(values))
        result.specimen_k[spec.name] = float(np.median(k[:, j]))
    _posterior_predictive(result, specimens)


def _posterior_predictive(result: BicepResult, specimens) -> None:
    """How well the fitted line explains the specimens it was fitted to."""
    k = np.array([result.specimen_k.get(s.name, np.nan) for s in specimens])
    b = np.array([result.specimen_b.get(s.name, np.nan) for s in specimens])
    good = np.isfinite(k) & np.isfinite(b)
    if good.sum() < 2 or not np.isfinite(result.b_site):
        return
    predicted = result.b_site + result.slope * k[good]
    residual = b[good] - predicted
    result.sigma_b = float(np.std(residual, ddof=1)) if good.sum() > 1 else np.nan
    spread = float(np.var(b[good]))
    result.ppc = {"rms_residual": float(np.sqrt(np.mean(residual ** 2))),
                  "max_residual": float(np.max(np.abs(residual))),
                  "r_squared": float(1 - np.mean(residual ** 2) / spread) if spread else np.nan,
                  "n": int(good.sum())}


# ---------------------------------------------------------------------------
# Convergence diagnostics
# ---------------------------------------------------------------------------
def split_chains(chains: np.ndarray) -> np.ndarray:
    """Each chain cut in two halves, so that a drift within a chain shows as disagreement."""
    chains = np.asarray(chains, dtype=float)
    half = chains.shape[1] // 2
    return np.vstack([chains[:, :half], chains[:, half:2 * half]])


def split_r_hat(chains: np.ndarray) -> float:
    """Split R-hat: :func:`gelman_rubin` of the half-chains (Vehtari et al., 2021)."""
    return gelman_rubin(split_chains(chains))


def gelman_rubin(chains: np.ndarray) -> float:
    """R-hat (Gelman & Rubin, 1992) for a (chains, draws) array."""
    chains = np.asarray(chains, dtype=float)
    m, n = chains.shape
    if m < 2 or n < 2:
        return np.nan
    means = chains.mean(axis=1)
    variances = chains.var(axis=1, ddof=1)
    w = float(np.mean(variances))
    b = n * float(np.var(means, ddof=1))
    if w <= 0:
        return np.nan
    var_hat = (n - 1) / n * w + b / n
    return float(math.sqrt(var_hat / w))


def effective_sample_size(chains: np.ndarray) -> float:
    """Effective sample size from the autocorrelation of the pooled chains."""
    chains = np.asarray(chains, dtype=float)
    m, n = chains.shape
    if m < 1 or n < 4:
        return np.nan
    means = chains.mean(axis=1)
    variances = chains.var(axis=1, ddof=1)
    w = float(np.mean(variances))
    if w <= 0:
        return float(m * n)
    var_hat = (n - 1) / n * w + (n * float(np.var(means, ddof=1)) / n if m > 1 else 0.0)
    rho_sum, t = 0.0, 1
    while t < n - 2:
        rho_t = 1.0 - (w - _mean_autocov(chains, t)) / var_hat
        rho_t1 = 1.0 - (w - _mean_autocov(chains, t + 1)) / var_hat
        if rho_t + rho_t1 < 0:
            break
        rho_sum += rho_t + rho_t1
        t += 2
    tau = 1.0 + 2.0 * rho_sum
    return float(m * n / max(tau, 1e-6))


def _mean_autocov(chains: np.ndarray, lag: int) -> float:
    values = []
    for chain in chains:
        centred = chain - chain.mean()
        if lag >= len(centred):
            continue
        values.append(float(np.mean(centred[:len(centred) - lag] * centred[lag:])))
    return float(np.mean(values)) if values else 0.0


# ---------------------------------------------------------------------------
# Saving and loading
# ---------------------------------------------------------------------------
def save(result: BicepResult, path: str) -> str:
    """Write a result. ``.nc`` uses NetCDF when xarray is installed, else JSON."""
    if path.endswith(".nc"):
        try:
            return _save_netcdf(result, path)
        except ImportError:
            path = path[:-3] + ".json"
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(result.to_dict(), fh, indent=2, sort_keys=True, default=_json_default)
    return path


def _json_default(value):
    if isinstance(value, (np.integer,)):
        return int(value)
    if isinstance(value, (np.floating,)):
        return float(value)
    if isinstance(value, np.ndarray):
        return value.tolist()
    raise TypeError(type(value))


def _save_netcdf(result: BicepResult, path: str) -> str:
    import xarray as xr
    payload = result.to_dict()
    data = xr.Dataset(
        {"b_site": ("draw", np.asarray(result.samples if result.samples is not None else [])),
         "slope": ("draw", np.asarray(result.slope_samples
                                      if result.slope_samples is not None else []))},
        attrs={k: (json.dumps(v) if isinstance(v, (dict, list)) else v)
               for k, v in payload.items()
               if k not in ("samples", "slope_samples") and v is not None})
    data.to_netcdf(path)
    return path


def load(path: str) -> BicepResult:
    """Read back a saved result."""
    if path.endswith(".nc"):
        import xarray as xr
        with xr.open_dataset(path) as data:
            payload = {}
            for key, value in data.attrs.items():
                try:
                    payload[key] = json.loads(value) if isinstance(value, str) and \
                        value[:1] in "[{" else value
                except (json.JSONDecodeError, TypeError):
                    payload[key] = value
            samples = np.asarray(data["b_site"].values)
            slopes = np.asarray(data["slope"].values)
    else:
        with open(path, encoding="utf-8") as fh:
            payload = json.load(fh)
        samples = np.asarray(payload.pop("samples") or [])
        slopes = np.asarray(payload.pop("slope_samples") or [])
    fields = {f for f in BicepResult.__dataclass_fields__}
    result = BicepResult(**{k: v for k, v in payload.items() if k in fields})
    result.samples, result.slope_samples = samples, slopes
    return result


# ---------------------------------------------------------------------------
# MagIC output
# ---------------------------------------------------------------------------
def sites_rows(results: Sequence[BicepResult], analysts: str = "") -> List[dict]:
    """MagIC 3 sites rows for a set of BiCEP results.

    Written as ``int_abs`` with ``int_abs_sigma`` from the credible interval and
    the BiCEP method code, so that a BiCEP site result never overwrites the
    specimen interpretations it was computed from.
    """
    rows = []
    for result in results:
        if not np.isfinite(result.b_site):
            continue
        half = (result.ci_high - result.ci_low) / 2.0
        rows.append({
            "site": result.site,
            "int_abs": result.b_site * 1e-6,
            "int_abs_sigma": half * 1e-6 if np.isfinite(half) else None,
            "int_n_specimens": len(result.specimens),
            "method_codes": "LP-PI-TRM:IE-BICEP",
            "description": (f"BiCEP (Cych et al. 2021), {result.method} sampler, "
                            f"95% credible interval {result.ci_low:.1f}-{result.ci_high:.1f} uT"),
            "citations": "This study; " + DOI,
            "analysts": analysts,
            "result_quality": "g" if result.converged or result.method == "bootstrap" else "b",
        })
    return rows
