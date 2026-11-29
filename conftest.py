"""Root pytest configuration.

The mutation gate runs one pytest process per mutant, concurrently. Pytest's
default basetemp is a single per-user tree whose session cleanup sweeps
siblings, so one process could delete another's ``tmp_path`` and crash it
outside any test. ``codedoctor.lib.testing.basetemp`` gives each invocation a
private basetemp instead.
"""

from __future__ import annotations

from typing import Final


pytest_plugins: Final = ("codedoctor.lib.testing.basetemp",)
