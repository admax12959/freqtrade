"""Module entrypoint for `python -m research.phase_transition`."""

from __future__ import annotations

import sys

from research.phase_transition.cli import main


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
