"""The stylesheets follow docs/ui-ux-design-standards-and-design-vocabulary.html (A1–A4).

A static guard against drift; the full computed-style audit runs in a browser (see README, Design system).
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SHEETS = sorted([*ROOT.glob("gui/static/*.css"), *ROOT.glob("plugin/*/static/*.css")])
SCALE = {44, 32, 24, 18, 16, 14, 12, 11}          # A1 type scale, px
RADII = {0, 2, 6, 10, 14, 20}                     # A4 tokens (2 px only for 2 px-wide marks)


def rules():
    for sheet in SHEETS:
        text = re.sub(r"/\*.*?\*/", "", sheet.read_text(encoding="utf-8"), flags=re.S)
        for selector, body in re.findall(r"([^{}]+)\{([^{}]*)\}", text):
            yield sheet.name, selector.strip(), body


def test_font_sizes_are_on_the_type_scale():
    bad = []
    for sheet, selector, body in rules():
        for size in re.findall(r"font-size:\s*([0-9.]+)px", body) + re.findall(r"\bfont:[^;]*?\b([0-9.]+)px", body):
            if float(size) not in SCALE:
                bad.append(f"{sheet}: {selector} {size}px")
    assert not bad, "\n".join(bad)


def test_headings_use_weight_600():
    bad = [f"{sheet}: {selector}" for sheet, selector, body in rules()
           if re.search(r"\bh[123]\b", selector) and re.search(r"font:\s*500\s+var\(--fs-h[123]\)", body)]
    assert not bad, "\n".join(bad)


def test_radii_are_tokens_or_concentric():
    bad = []
    for sheet, selector, body in rules():
        for value in re.findall(r"border-radius:\s*([0-9.]+)px", body):
            if float(value) not in RADII:
                bad.append(f"{sheet}: {selector} {value}px")
    assert not bad, "\n".join(bad)


def test_controls_are_40px_and_touch_targets_44px():
    app = (ROOT / "gui/static/app.css").read_text(encoding="utf-8")
    assert re.search(r"\.icon-btn\s*\{[^}]*height:\s*var\(--control-h\)", app)
    assert re.search(r"@media \(pointer: coarse\)\s*\{[^@]*min-height:\s*44px", app)
    controls = re.compile(r"button|btn|\.act\b|\binput\b|\.input\b|select")
    for sheet, selector, body in rules():
        if not controls.search(selector):
            continue
        for value in re.findall(r"(?<![-\w])height:\s*(3[3-9])px", body):
            raise AssertionError(f"{sheet}: {selector} height {value}px (MD controls are 40px, SM 32px)")


def test_tabular_numerals_and_reduced_motion_are_global():
    app = (ROOT / "gui/static/app.css").read_text(encoding="utf-8")
    assert ":where(body *) { font-variant-numeric: tabular-nums !important; }" in app
    assert "@media (prefers-reduced-motion: reduce)" in app
