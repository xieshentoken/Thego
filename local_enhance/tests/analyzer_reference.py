"""Optional private reference data, kept outside the checkout.

Set THEGO_ANALYZER_REFERENCE to the local JSON reference for the fixture
directories selected by THEGO_ANALYZER_FIXTURES and THEGO_ANALYZER_CCX_*.
The reference must be independently supplied, never inferred from the test run.
"""
import json
import os
from pathlib import Path


def reference(section):
    path = os.environ.get("THEGO_ANALYZER_REFERENCE")
    if not path:
        raise ValueError("Set THEGO_ANALYZER_REFERENCE for the selected Analyzer fixtures.")
    return json.loads(Path(path).read_text(encoding="utf-8"))[section]


def fixture_name(value):
    if not isinstance(value, str) or not value or value in {".", ".."} or Path(value).name != value:
        raise ValueError("Expected a single fixture directory name.")
    return value
