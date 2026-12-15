"""Standalone Method of Moving Asymptotes (Svanberg 1987/2007) for ONE constraint.

    min_x f0(x)   s.t.  g(x) <= 0,   xmin <= x <= xmax

Both workbench problems have exactly one constraint (T_KS <= K_j or
V_dia <= V_budget), so the MMA sub-problem's dual is one-dimensional and is
solved robustly by bisection.  An artificial variable y >= 0 with cost
c*y + d*y^2/2 (Svanberg's standard safeguard) keeps the sub-problem feasible
even from an infeasible start.  Asymptote and p/q update rules follow
Svanberg's 2007 MMA notes (raa0 = 1e-5, albefa = 0.1, asyinit = 0.5,
asyincr = 1.2, asydecr = 0.7), plus an explicit move limit.
"""
from __future__ import annotations

import numpy as np


class MMA:
    def __init__(self, n: int, xmin, xmax, *, move: float = 0.2, asyinit: float = 0.5,
                 asyincr: float = 1.2, asydecr: float = 0.7, c: float = 1000.0, d: float = 1.0,
                 raa0: float = 1e-5, albefa: float = 0.1):
        self.n = n
        self.xmin = np.broadcast_to(np.asarray(xmin, dtype=float), (n,)).copy()
        self.xmax = np.broadcast_to(np.asarray(xmax, dtype=float), (n,)).copy()
        if np.any(self.xmax <= self.xmin):
            raise ValueError("MMA: xmax must exceed xmin")
        self.move, self.asyinit, self.asyincr, self.asydecr = move, asyinit, asyincr, asydecr
        self.c, self.d, self.raa0, self.albefa = c, d, raa0, albefa
        self.reset()

    def reset(self) -> None:
        """Forget asymptote history (call when the problem changes, e.g. new projection beta)."""
        self.it = 0
        self.xold1 = self.xold2 = None
        self.low = self.upp = None
        self.lam = 0.0

    def update(self, x, f0: float, df0, g: float, dg) -> np.ndarray:
        x = np.asarray(x, dtype=float)
        df0 = np.asarray(df0, dtype=float)
        dg = np.asarray(dg, dtype=float)
        self.it += 1
        dx = self.xmax - self.xmin

        # ---------------------------------------------------- asymptotes
        if self.it <= 2 or self.xold2 is None:
            low = x - self.asyinit * dx
            upp = x + self.asyinit * dx
        else:
            zzz = (x - self.xold1) * (self.xold1 - self.xold2)
            gamma = np.where(zzz > 0, self.asyincr, np.where(zzz < 0, self.asydecr, 1.0))
            low = x - gamma * (self.xold1 - self.low)
            upp = x + gamma * (self.upp - self.xold1)
            low = np.clip(low, x - 10.0 * dx, x - 0.01 * dx)
            upp = np.clip(upp, x + 0.01 * dx, x + 10.0 * dx)

        alpha = np.maximum.reduce([self.xmin, low + self.albefa * (x - low), x - self.move * dx])
        beta = np.minimum.reduce([self.xmax, upp - self.albefa * (upp - x), x + self.move * dx])

        ux, xl = upp - x, x - low
        ux2, xl2 = ux * ux, xl * xl
        reg = self.raa0 / dx

        def pq(df):
            pos, neg = np.maximum(df, 0.0), np.maximum(-df, 0.0)
            return ux2 * (1.001 * pos + 0.001 * neg + reg), xl2 * (0.001 * pos + 1.001 * neg + reg)

        p0, q0 = pq(df0)
        p1, q1 = pq(dg)
        b1 = float(np.sum(p1 / ux + q1 / xl)) - g  # g~(x') = sum(p1/(U-x') + q1/(x'-L)) - b1

        def x_of(lam: float) -> np.ndarray:
            sP = np.sqrt(p0 + lam * p1)
            sQ = np.sqrt(q0 + lam * q1)
            return np.clip((low * sP + upp * sQ) / (sP + sQ), alpha, beta)

        def dual_grad(lam: float) -> float:
            xs = x_of(lam)
            y = max(0.0, (lam - self.c) / self.d)
            return float(np.sum(p1 / (upp - xs) + q1 / (xs - low))) - b1 - y

        if dual_grad(0.0) <= 0.0:
            lam = 0.0
        else:
            lo, hi = 0.0, max(1.0, 2.0 * self.lam)
            while dual_grad(hi) > 0.0:
                lo, hi = hi, 2.0 * hi
                if hi > 1e15:
                    break
            for _ in range(200):
                mid = 0.5 * (lo + hi)
                if dual_grad(mid) > 0.0:
                    lo = mid
                else:
                    hi = mid
                if hi - lo <= 1e-12 * max(1.0, hi):
                    break
            lam = 0.5 * (lo + hi)

        xnew = x_of(lam)
        self.lam = lam
        self.low, self.upp = low, upp
        self.xold2, self.xold1 = self.xold1, x.copy()
        return xnew
