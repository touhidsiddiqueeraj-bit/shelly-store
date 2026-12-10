"""Minimal self-check for the data layer. Run: python3 selftest.py"""

import os
import tempfile

import shelly_store as store

assert store._parse_output('[{"Name":"x"}]') == [{"Name": "x"}]
assert store._parse_output('noise\n[JSON][1,2][/JSON]\nnoise') == [1, 2]
assert store._parse_output("warning: something") is None
assert store.format_size(0) == ""
assert store.format_size(1536) == "1.5 KiB"

with tempfile.NamedTemporaryFile("w", suffix=".desktop", delete=False) as handle:
    handle.write("[Desktop Entry]\nName=Hidden Tool\nIcon=tool\nNoDisplay=true\n")
    hidden = handle.name
with tempfile.NamedTemporaryFile("w", suffix=".desktop", delete=False) as handle:
    handle.write("[Desktop Entry]\nName=Visible App\nIcon=app\n")
    visible = handle.name
try:
    assert store._read_desktop(hidden) is None
    assert store._read_desktop(visible) == {"name": "Visible App", "icon": "app"}
finally:
    os.unlink(hidden)
    os.unlink(visible)

print("selftest ok")
