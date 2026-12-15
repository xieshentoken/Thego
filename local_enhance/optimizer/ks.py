"""Kreisselmeier-Steinhauser smooth maximum of the chip temperature (spec 2.3).

Two forms are available (``optimization.ks_form``):

``"sum"`` (default) — classic KS, an UPPER bound of the true peak:

    T_KS = T_ref + (1/beta) ln( sum_j exp(beta (T_j - T_ref)) )
    T_max <= T_KS <= T_max + ln(N)/beta

  so the constraint T_KS <= K_j guarantees the real junction temperature
  T_max <= K_j.  When one cell dominates (sharp hotspot) the overshoot is
  ~0 (0.002 K on the demo); it reaches ln(N)/beta only for a perfectly flat
  temperature field.

``"mean"`` — the volume-averaged form written in the spec:

    T_KS = T_ref + (1/beta) ln( sum_j V_j exp(beta (T_j - T_ref)) / sum_j V_j )

  a LOWER bound (T_max - ln(N)/beta <= T_KS <= T_max).  With an active
  constraint the true T_max overshoots K_j by up to ln(N)/beta, a gap that
  grows with mesh refinement (0.78 K on the demo: ln(50)/5).

T_ref = max_j T_j is used for overflow protection in both forms.
"""
from __future__ import annotations

import numpy as np

KS_FORMS = ("sum", "mean")


def ks_aggregate(T: np.ndarray, V: np.ndarray, beta: float, form: str = "sum") -> tuple[float, np.ndarray]:
    """Return (T_KS, dT_KS/dT_j) for the cells (or nodes) passed in."""
    T = np.asarray(T, dtype=float)
    V = np.asarray(V, dtype=float)
    T_ref = float(T.max())
    e = np.exp(beta * (T - T_ref))
    if form == "sum":
        S = e.sum()
        return float(T_ref + np.log(S) / beta), e / S
    if form == "mean":
        w = V * e
        S = w.sum()
        return float(T_ref + np.log(S / V.sum()) / beta), w / S
    raise ValueError(f"unknown KS form '{form}' (use one of {KS_FORMS})")


def ks_aggregate_spacetime(T_hist: np.ndarray, V: np.ndarray, dt: np.ndarray, beta: float,
                           form: str = "sum", tau: float | None = None, window: np.ndarray | None = None):
    """Smooth peak over chip cells j AND time steps n (transient analysis).

    ``T_hist`` has shape (N_t, N_chip) for steps n = 1..N_t with step lengths ``dt``.

    ``"sum"``:  T_ref + (1/beta) ln( sum_n (dt_n/tau) sum_j exp(beta (T_j^n - T_ref)) )
        A Riemann sum of a time integral, so it converges as dt -> 0 instead of growing
        with the number of steps (a plain sum over steps adds up to ln(N_t)/beta of bias).
        It is an upper bound in space; in time it is not strict, so Stage 2 judges T_max.
    ``"mean"``: weights V_j dt_n / (V_chip * t_window)  (volume-time average, lower bound).

    ``window`` (bool per step) restricts the aggregation to t_n >= ks_window_start.
    Returns (T_ks, dT_ks/dT_hist (N_t, N_chip), (n_peak, j_peak)).
    """
    T_hist = np.asarray(T_hist, dtype=float)
    dt = np.asarray(dt, dtype=float)
    win = np.ones(len(dt), dtype=bool) if window is None else np.asarray(window, dtype=bool)
    if not win.any():
        raise ValueError("the KS time window contains no time step")
    Tw = np.where(win[:, None], T_hist, -np.inf)
    n_pk, j_pk = np.unravel_index(int(np.argmax(Tw)), Tw.shape)
    T_ref = float(T_hist[n_pk, j_pk])
    e = np.where(win[:, None], np.exp(beta * (np.where(win[:, None], T_hist, T_ref) - T_ref)), 0.0)
    if form == "sum":
        tau = float(tau) if tau else float(dt[win].sum()) / 100.0
        w = (dt / tau)[:, None] * np.ones_like(T_hist)
        S = float((w * e).sum())
        return T_ref + np.log(S) / beta, w * e / S, (int(n_pk), int(j_pk))
    if form == "mean":
        w = dt[:, None] * np.asarray(V, dtype=float)[None, :]
        S = float((w * e).sum())
        norm = float(dt[win].sum() * np.sum(V))
        return T_ref + np.log(S / norm) / beta, w * e / S, (int(n_pk), int(j_pk))
    raise ValueError(f"unknown KS form '{form}' (use one of {KS_FORMS})")
