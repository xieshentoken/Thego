"""Small, bounded scalar expression language for material correlations (K, canonical output unit)."""

import ast
import math
from functools import lru_cache

import numpy as np
from numpy.polynomial import Polynomial

FUNCTIONS = {"exp": math.exp, "log": math.log, "sqrt": math.sqrt}
TOLERANCE = 0.005


@lru_cache(maxsize=128)
def parse_formula(text):
    if not text or len(text) > 200:
        raise ValueError("Use a formula of 1–200 characters.")
    try:
        tree = ast.parse(text, mode="eval")
    except (SyntaxError, RecursionError, ValueError) as exc:
        raise ValueError("Invalid correlation syntax.") from exc
    if sum(1 for _ in ast.walk(tree)) > 64:
        raise ValueError("Formula too complex.")

    def build(node):
        if (
            isinstance(node, ast.Constant)
            and type(node.value) in (int, float)
            and abs(node.value) <= 1.0e30
        ):
            return lambda t, r: float(node.value)
        if isinstance(node, ast.Name) and node.id in ("T", "Tref"):
            return lambda t, r: t if node.id == "T" else r
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
            f = build(node.operand)
            return f if isinstance(node.op, ast.UAdd) else lambda t, r: -f(t, r)
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id in FUNCTIONS
            and len(node.args) == 1
            and not node.keywords
        ):
            f = build(node.args[0])
            return lambda t, r: FUNCTIONS[node.func.id](f(t, r))
        if isinstance(node, ast.BinOp):
            a, b = build(node.left), build(node.right)
            if isinstance(node.op, ast.Add):
                return lambda t, r: a(t, r) + b(t, r)
            if isinstance(node.op, ast.Sub):
                return lambda t, r: a(t, r) - b(t, r)
            if isinstance(node.op, ast.Mult):
                return lambda t, r: a(t, r) * b(t, r)
            if isinstance(node.op, ast.Div):
                return lambda t, r: a(t, r) / b(t, r)
            if (
                isinstance(node.op, ast.Pow)
                and isinstance(node.right, ast.Constant)
                and abs(node.right.value) <= 8
            ):
                return lambda t, r: math.pow(a(t, r), b(t, r))
        raise ValueError("Use T, Tref, numbers, + - * / ** and exp, log, sqrt only.")

    return build(tree.body)


def evaluate(text, t, reference):
    try:
        value = parse_formula(text)(float(t), float(reference))
    except (ArithmeticError, ValueError) as exc:
        raise ValueError(f"Invalid expression at {t:g} K: {exc}") from exc
    if not math.isfinite(value):
        raise ValueError(f"Non-finite expression at {t:g} K.")
    return value


def fit_points(points, degree):
    if len(points) <= degree or degree not in range(1, 4):
        raise ValueError("Use degree 1–3 and more measurements than the degree.")
    values = np.asarray(points, dtype=float)
    if (values.ndim != 2 or values.shape[1] != 2 or not np.isfinite(values).all()
            or np.any(np.diff(values[:, 0]) <= 0)):
        raise ValueError("Use finite measurements with strictly increasing temperatures.")
    t, y = values.T
    ref = float(t.mean())
    p = Polynomial.fit(t - ref, y, degree).convert()
    residual = abs(p(t - ref) - y)
    error = max(residual / np.maximum(abs(y), max(1.0e-12, max(abs(y)) * 1.0e-9)))
    if not math.isfinite(error) or error > TOLERANCE:
        raise ValueError(
            f"Maximum sample error {error:.3%} exceeds {TOLERANCE:.1%}. Keep the measurements."
        )
    return {
        "kind": "polynomial",
        "range_K": [t[0], t[-1]],
        "reference_K": ref,
        "coefficients": p.coef.tolist(),
        "measured": points,
    }, {"max_relative": error, "rms": float(np.sqrt(np.mean(residual**2)))}
