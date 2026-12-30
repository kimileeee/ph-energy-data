"""Run the whole pipeline: uv run python -m pipeline [--offline]

--offline skips fetch and the live source checks, rebuilding from data/raw and the last data/qa outputs.
The unattended monthly run is pipeline/refresh.py, which calls this and reports what changed.
"""

import sys

from pipeline import coverage, doe, fetch, geo, publish, reliability, report, site, verify


def run(offline: bool = False) -> None:
    steps = ([doe, coverage, geo, reliability, publish, report, site] if offline
             else [fetch, doe, coverage, geo, verify, reliability, publish, report, site])
    for step in steps:
        print(f"== {step.__name__}", file=sys.stderr)
        try:
            step.main()
        except Exception as e:
            if step is not reliability:  # NEA's quarterly figures are a side table: the committed file stands
                raise
            fetch.problem("nea", f"{type(e).__name__}: {e}")


if __name__ == "__main__":
    run("--offline" in sys.argv)
