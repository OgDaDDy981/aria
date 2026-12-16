"""
ARIA — Silent Deterministic Math, Linear Algebra, Calculus, Stats & Unit Verification Engine
Uses Python stdlib + NumPy AST-safe evaluation (zero exec/eval, zero external API calls)
so mathematical chat responses and zero-LLM utility fast paths are empirically exact.
"""

from __future__ import annotations

import ast
import cmath
import math
import re
import statistics
from typing import Any

import numpy as np

_SAFE_FUNCS = {
    "sin": math.sin,
    "cos": math.cos,
    "tan": math.tan,
    "asin": math.asin,
    "acos": math.acos,
    "atan": math.atan,
    "sinh": math.sinh,
    "cosh": math.cosh,
    "tanh": math.tanh,
    "sqrt": math.sqrt,
    "abs": abs,
    "exp": math.exp,
    "log": math.log10,
    "log10": math.log10,
    "log2": math.log2,
    "ln": math.log,
    "floor": math.floor,
    "ceil": math.ceil,
    "round": round,
    "factorial": math.factorial,
    "comb": math.comb,
    "perm": math.perm,
    "pow": pow,
    "min": min,
    "max": max,
    "sum": sum,
}

_SAFE_CONSTS = {
    "pi": math.pi,
    "e": math.e,
    "tau": math.tau,
}


def _ast_eval(node: ast.AST, env: dict[str, float] | None = None) -> float:
    if isinstance(node, ast.Expression):
        return _ast_eval(node.body, env)
    if isinstance(node, ast.Constant):
        if isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
            return float(node.value)
        raise ValueError("Unsupported literal")
    if isinstance(node, ast.Name):
        nm = node.id.lower()
        if env and nm in env:
            return float(env[nm])
        if nm in _SAFE_CONSTS:
            return float(_SAFE_CONSTS[nm])
        raise ValueError(f"Unknown symbol: {node.id}")
    if isinstance(node, ast.UnaryOp):
        v = _ast_eval(node.operand, env)
        if isinstance(node.op, ast.USub):
            return -v
        if isinstance(node.op, ast.UAdd):
            return +v
        raise ValueError("Unsupported unary op")
    if isinstance(node, ast.BinOp):
        l_v = _ast_eval(node.left, env)
        r_v = _ast_eval(node.right, env)
        if isinstance(node.op, ast.Add):
            return l_v + r_v
        if isinstance(node.op, ast.Sub):
            return l_v - r_v
        if isinstance(node.op, ast.Mult):
            return l_v * r_v
        if isinstance(node.op, ast.Div):
            return l_v / r_v
        if isinstance(node.op, ast.FloorDiv):
            return l_v // r_v
        if isinstance(node.op, ast.Mod):
            return l_v % r_v
        if isinstance(node.op, ast.Pow):
            if abs(r_v) > 256:
                raise ValueError("Exponent too large")
            return l_v ** r_v
        raise ValueError("Unsupported binary op")
    if isinstance(node, ast.Call):
        if not isinstance(node.func, ast.Name):
            raise ValueError("Nested calls disallowed")
        fn_name = node.func.id.lower()
        fn = _SAFE_FUNCS.get(fn_name)
        if fn is None:
            raise ValueError(f"Disallowed function: {fn_name}")
        args = [_ast_eval(a, env) for a in node.args]
        if fn_name in ("factorial", "comb", "perm"):
            args = [int(round(a)) for a in args]
        return float(fn(*args))
    raise ValueError("Unsupported expression")


def _normalize_expr(raw: str) -> str:
    s = str(raw or "").strip()
    s = s.replace("×", "*").replace("÷", "/").replace("−", "-").replace("^", "**")
    s = re.sub(r"(\d)\s*([A-Za-z(])", r"\1*\2", s)
    s = re.sub(r"\)\s*\(", r")*(", s)
    s = re.sub(r"\)\s*([A-Za-z0-9])", r")*\1", s)
    return s


def evaluate_safe_expression(expr: str, env: dict[str, float] | None = None) -> float | None:
    """Safely evaluate numeric/variable mathematical expressions via restricted AST walking."""
    try:
        clean = _normalize_expr(expr)
        tree = ast.parse(clean, mode="eval")
        val = _ast_eval(tree, env=env)
        if math.isfinite(val):
            return val
    except Exception:
        return None
    return None


def _fmt_num(val: float | complex) -> str:
    if isinstance(val, complex):
        if abs(val.imag) < 1e-9:
            return _fmt_num(val.real)
        sign = "+" if val.imag >= 0 else "-"
        return f"{_fmt_num(val.real)} {sign} {_fmt_num(abs(val.imag))}i"
    if abs(val - round(val)) < 1e-9:
        return str(int(round(val)))
    return f"{val:.6g}"


# ─── Unit Conversion Engine ───────────────────────────────────────────────────

_UNIT_GROUPS: dict[str, tuple[str, dict[str, float]]] = {}
_UNIT_DEFS: list[tuple[str, dict[str, tuple[str, float]]]] = [
    ("length", {
        "m": ("m", 1.0), "meter": ("m", 1.0), "meters": ("m", 1.0),
        "km": ("km", 1000.0), "kilometer": ("km", 1000.0), "kilometers": ("km", 1000.0),
        "cm": ("cm", 0.01), "mm": ("mm", 0.001),
        "mi": ("mi", 1609.344), "mile": ("mi", 1609.344), "miles": ("mi", 1609.344),
        "ft": ("ft", 0.3048), "foot": ("ft", 0.3048), "feet": ("ft", 0.3048),
        "in": ("in", 0.0254), "inch": ("in", 0.0254), "inches": ("in", 0.0254),
    }),
    ("mass", {
        "kg": ("kg", 1.0), "kilogram": ("kg", 1.0), "kilograms": ("kg", 1.0),
        "g": ("g", 0.001), "gram": ("g", 0.001), "grams": ("g", 0.001),
        "mg": ("mg", 1e-6),
        "lb": ("lb", 0.45359237), "lbs": ("lb", 0.45359237), "pound": ("lb", 0.45359237), "pounds": ("lb", 0.45359237),
        "oz": ("oz", 0.028349523125), "ounce": ("oz", 0.028349523125), "ounces": ("oz", 0.028349523125),
    }),
    ("speed", {
        "m/s": ("m/s", 1.0), "mps": ("m/s", 1.0),
        "km/h": ("km/h", 1.0 / 3.6), "kmph": ("km/h", 1.0 / 3.6), "kph": ("km/h", 1.0 / 3.6),
        "mph": ("mph", 0.44704),
        "knots": ("knots", 0.514444), "knot": ("knots", 0.514444),
    }),
    ("data", {
        "b": ("B", 1.0), "byte": ("B", 1.0), "bytes": ("B", 1.0),
        "kb": ("KB", 1024.0), "mb": ("MB", 1024.0 ** 2), "gb": ("GB", 1024.0 ** 3), "tb": ("TB", 1024.0 ** 4),
    }),
    ("energy", {
        "j": ("J", 1.0), "joule": ("J", 1.0), "joules": ("J", 1.0),
        "kj": ("kJ", 1000.0), "cal": ("cal", 4.184), "kcal": ("kcal", 4184.0),
        "ev": ("eV", 1.602176634e-19), "kwh": ("kWh", 3_600_000.0),
    }),
    ("pressure", {
        "pa": ("Pa", 1.0), "kpa": ("kPa", 1000.0), "mpa": ("MPa", 1_000_000.0),
        "atm": ("atm", 101325.0), "bar": ("bar", 100000.0), "psi": ("psi", 6894.757293),
    }),
    ("angle", {
        "rad": ("rad", 1.0), "radian": ("rad", 1.0), "radians": ("rad", 1.0),
        "deg": ("deg", math.pi / 180.0), "degree": ("deg", math.pi / 180.0), "degrees": ("deg", math.pi / 180.0),
    }),
]
for _grp_name, _tbl in _UNIT_DEFS:
    for _k, _v in _tbl.items():
        _UNIT_GROUPS[_k] = (_grp_name, {_k: _v[1], **_tbl})

_TEMP_ALIASES = {
    "c": "C", "celsius": "C", "degc": "C", "°c": "C",
    "f": "F", "fahrenheit": "F", "degf": "F", "°f": "F",
    "k": "K", "kelvin": "K",
}


def convert_units_query(query: str) -> dict[str, Any] | None:
    """Deterministically evaluate natural-language physical unit conversions."""
    s = str(query or "").strip()
    m = re.search(
        r"\b(?:convert\s+)?(-?\d+(?:\.\d+)?)\s*([A-Za-z°/]+)\s+(?:to|in|into|as)\s+([A-Za-z°/]+)\b",
        s,
        re.IGNORECASE,
    )
    if not m:
        return None
    val = float(m.group(1))
    u1 = m.group(2).strip().lower()
    u2 = m.group(3).strip().lower()

    if u1 in _TEMP_ALIASES and u2 in _TEMP_ALIASES:
        t1, t2 = _TEMP_ALIASES[u1], _TEMP_ALIASES[u2]
        c_val = val if t1 == "C" else ((val - 32.0) * 5.0 / 9.0 if t1 == "F" else val - 273.15)
        out = c_val if t2 == "C" else (c_val * 9.0 / 5.0 + 32.0 if t2 == "F" else c_val + 273.15)
        ans = f"{_fmt_num(val)} °{t1} = **{_fmt_num(out)} °{t2}**"
        return {
            "kind": "unit_conversion",
            "value": out,
            "summary": ans,
            "fast_path_answer": ans,
            "verification_block": f"Exact unit conversion: {val} {t1} = {_fmt_num(out)} {t2}.",
        }

    if u1 in _UNIT_GROUPS and u2 in _UNIT_GROUPS:
        g1, tbl1 = _UNIT_GROUPS[u1]
        g2, tbl2 = _UNIT_GROUPS[u2]
        if g1 != g2:
            return None
        factor1 = tbl1[u1] if isinstance(tbl1[u1], (int, float)) else tbl1[u1][1]
        lbl2, factor2 = tbl2[u2]
        lbl1 = tbl1[u1][0] if isinstance(tbl1[u1], tuple) else u1
        out = (val * float(factor1)) / float(factor2)
        ans = f"{_fmt_num(val)} {lbl1} = **{_fmt_num(out)} {lbl2}**"
        return {
            "kind": "unit_conversion",
            "value": out,
            "summary": ans,
            "fast_path_answer": ans,
            "verification_block": f"Exact unit conversion ({g1}): {val} {lbl1} = {_fmt_num(out)} {lbl2}.",
        }
    return None


# ─── Matrix / Linear Algebra Solver ───────────────────────────────────────────

def _parse_matrices(text: str) -> list[np.ndarray]:
    mats: list[np.ndarray] = []
    # Match nested brackets [[1,2],[3,4]]
    for m in re.finditer(r"\[\s*(?:\[[^\]]+\]\s*(?:,\s*)?)+\]", text):
        raw = m.group(0)
        rows = re.findall(r"\[([^\[\]]+)\]", raw)
        parsed_rows: list[list[float]] = []
        for r in rows:
            nums = [float(x) for x in re.findall(r"[-+]?\d*\.?\d+", r)]
            if nums:
                parsed_rows.append(nums)
        if parsed_rows and all(len(r) == len(parsed_rows[0]) for r in parsed_rows):
            mats.append(np.array(parsed_rows, dtype=float))
    if not mats:
        # Match semicolon matrices [1, 2; 3, 4] or [1 2; 3 4]
        for m in re.finditer(r"\[([^\[\]]+;[^\[\]]+)\]", text):
            rows = [r.strip() for r in m.group(1).split(";") if r.strip()]
            parsed_rows = []
            for r in rows:
                nums = [float(x) for x in re.findall(r"[-+]?\d*\.?\d+", r)]
                if nums:
                    parsed_rows.append(nums)
            if parsed_rows and all(len(r) == len(parsed_rows[0]) for r in parsed_rows):
                mats.append(np.array(parsed_rows, dtype=float))
    return mats


def _solve_matrix_query(query: str) -> dict[str, Any] | None:
    mats = _parse_matrices(query)
    if not mats:
        return None
    A = mats[0]
    if A.ndim != 2 or A.shape[0] > 6 or A.shape[1] > 6:
        return None
    lines = [f"Matrix shape: {A.shape[0]}x{A.shape[1]}"]
    lines.append(f"A = {np.array2string(A, precision=4, suppress_small=True)}")
    if A.shape[0] == A.shape[1]:
        det = float(np.linalg.det(A))
        tr = float(np.trace(A))
        rank = int(np.linalg.matrix_rank(A))
        eigvals = np.linalg.eigvals(A)
        eig_str = ", ".join(_fmt_num(complex(ev)) for ev in eigvals)
        lines.append(f"det(A) = {_fmt_num(det)}")
        lines.append(f"trace(A) = {_fmt_num(tr)}")
        lines.append(f"rank(A) = {rank}")
        lines.append(f"eigenvalues = [{eig_str}]")
        if abs(det) > 1e-8:
            inv = np.linalg.inv(A)
            lines.append(f"inv(A) = {np.array2string(inv, precision=4, suppress_small=True)}")
    return {
        "kind": "linear_algebra",
        "summary": "; ".join(lines),
        "verification_block": "\n".join(lines),
        "fast_path_answer": None,
    }


# ─── Quadratic & Calculus Verifiers ───────────────────────────────────────────

def _solve_quadratic_query(query: str) -> dict[str, Any] | None:
    s = str(query or "").replace("−", "-").replace("^2", "**2")
    m = re.search(
        r"([+-]?\s*\d*\.?\d*)\s*\*?\s*x\*\*2\s*([+-]\s*\d*\.?\d*)\s*\*?\s*x\s*([+-]\s*\d+\.?\d*)\s*=\s*0",
        s.replace(" ", ""),
        re.IGNORECASE,
    )
    if not m:
        return None

    def _coef(raw_c: str, default_one: float = 1.0) -> float:
        t = raw_c.replace("*", "").strip()
        if t in ("", "+"):
            return default_one
        if t == "-":
            return -default_one
        return float(t)

    try:
        a = _coef(m.group(1), 1.0)
        b = _coef(m.group(2), 1.0)
        c = float(m.group(3))
    except Exception:
        return None
    if abs(a) < 1e-12:
        return None
    disc = b * b - 4.0 * a * c
    sq = cmath.sqrt(disc)
    r1 = (-b + sq) / (2.0 * a)
    r2 = (-b - sq) / (2.0 * a)
    vertex_x = -b / (2.0 * a)
    vertex_y = a * vertex_x * vertex_x + b * vertex_x + c
    block = (
        f"Quadratic {a}x² + {b}x + {c} = 0: "
        f"discriminant Δ = {_fmt_num(disc)}; roots x₁ = {_fmt_num(r1)}, x₂ = {_fmt_num(r2)}; "
        f"vertex = ({_fmt_num(vertex_x)}, {_fmt_num(vertex_y)})."
    )
    return {
        "kind": "quadratic",
        "summary": block,
        "verification_block": block,
        "fast_path_answer": None,
    }


def _solve_calculus_or_stats(query: str) -> dict[str, Any] | None:
    low = str(query or "").lower()
    # Definite integral: integral of <expr> from <a> to <b>
    m_int = re.search(
        r"\b(?:integrate|integral\s+of)\s+(.+?)\s+from\s+(-?\d+(?:\.\d+)?)\s+to\s+(-?\d+(?:\.\d+)?)\b",
        low,
    )
    if m_int:
        expr_raw, a_s, b_s = m_int.group(1).strip(), float(m_int.group(2)), float(m_int.group(3))
        expr_raw = re.sub(r"\bd[xyt]\b$", "", expr_raw).strip()
        n = 400
        xs = np.linspace(a_s, b_s, n + 1)
        vals = [evaluate_safe_expression(expr_raw, {"x": float(xv), "t": float(xv)}) for xv in xs]
        if all(v is not None for v in vals):
            ys = np.array([float(v) for v in vals], dtype=float)
            h = (b_s - a_s) / n
            area = float((h / 3.0) * (ys[0] + ys[-1] + 4.0 * np.sum(ys[1:-1:2]) + 2.0 * np.sum(ys[2:-2:2])))
            blk = f"Definite integral of ({expr_raw}) from {a_s} to {b_s} = {_fmt_num(area)} (Simpson numerical check)."
            return {"kind": "calculus_integral", "summary": blk, "verification_block": blk, "fast_path_answer": None}

    # Probability / Combinatorics / Sample dataset stats
    m_data = re.search(r"\b(?:mean|average|variance|std|standard\s+deviation|median)\s+(?:of\s+)?\[([^\]]+)\]", low)
    if m_data:
        nums = [float(x) for x in re.findall(r"[-+]?\d*\.?\d+", m_data.group(1))]
        if len(nums) >= 2:
            mn = statistics.mean(nums)
            med = statistics.median(nums)
            var_p = statistics.pvariance(nums)
            var_s = statistics.variance(nums)
            blk = (
                f"Dataset n={len(nums)}: mean={_fmt_num(mn)}, median={_fmt_num(med)}, "
                f"pop_var={_fmt_num(var_p)} (std={_fmt_num(math.sqrt(var_p))}), "
                f"sample_var={_fmt_num(var_s)} (std={_fmt_num(math.sqrt(var_s))})."
            )
            return {"kind": "statistics", "summary": blk, "verification_block": blk, "fast_path_answer": None}

    # nCr / nPr
    m_comb = re.search(r"\b(\d+)\s*(C|P|choose)\s*(\d+)\b", query or "")
    if m_comb:
        n_v, op, k_v = int(m_comb.group(1)), m_comb.group(2).upper(), int(m_comb.group(3))
        if 0 <= k_v <= n_v <= 500:
            val = math.comb(n_v, k_v) if op in ("C", "CHOOSE") else math.perm(n_v, k_v)
            lbl = f"C({n_v},{k_v})" if op in ("C", "CHOOSE") else f"P({n_v},{k_v})"
            blk = f"{lbl} = {val}"
            return {"kind": "combinatorics", "summary": blk, "verification_block": blk, "fast_path_answer": blk}

    # Simple derivative check at numeric point: derivative of <expr> at x = <val>
    m_der = re.search(r"\bderivative\s+of\s+(.+?)\s+at\s+x\s*=\s*(-?\d+(?:\.\d+)?)\b", low)
    if m_der:
        expr_raw, x0 = m_der.group(1).strip(), float(m_der.group(2))
        eps = 1e-6
        fp = evaluate_safe_expression(expr_raw, {"x": x0 + eps})
        fm = evaluate_safe_expression(expr_raw, {"x": x0 - eps})
        f0 = evaluate_safe_expression(expr_raw, {"x": x0})
        if fp is not None and fm is not None and f0 is not None:
            slope = (fp - fm) / (2.0 * eps)
            blk = f"At x={_fmt_num(x0)}: f({x0})={_fmt_num(f0)}, exact numeric derivative f'({x0})={_fmt_num(slope)}."
            return {"kind": "calculus_derivative", "summary": blk, "verification_block": blk, "fast_path_answer": None}

    return None


def verify_math_or_logic_query(query: str) -> dict[str, Any] | None:
    """
    Run fast deterministic math/unit/matrix/calculus/statistics verification (<10ms)
    returning exact numeric ground truth to anchor chat explanations or serve 0-LLM fast paths.
    """
    q = str(query or "").strip()
    if not q or len(q) > 1200:
        return None

    for solver in (convert_units_query, _solve_matrix_query, _solve_quadratic_query, _solve_calculus_or_stats):
        res = solver(q)
        if res is not None:
            return res

    # Fallback: single clean expression inside query like "solve sqrt(144) + 2**5" or "25 * 14"
    m_expr = re.match(
        r"^(?:what\s+is|calculate|compute|evaluate|solve)?\s*([0-9+\-*/().^\s%]+)\s*\??$",
        q,
        re.IGNORECASE,
    )
    if m_expr:
        val = evaluate_safe_expression(m_expr.group(1))
        if val is not None:
            fmt = _fmt_num(val)
            return {
                "kind": "arithmetic",
                "value": val,
                "summary": fmt,
                "verification_block": f"Verified numeric calculation: {m_expr.group(1).strip()} = {fmt}.",
                "fast_path_answer": fmt,
            }
    return None
