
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
