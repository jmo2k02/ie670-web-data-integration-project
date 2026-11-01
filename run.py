"""Run the overlap experiment with the active Python 3.11+ environment."""

from pathlib import Path

from overlap_analysis.cli import main

if __name__ == "__main__":
    raise SystemExit(main(project_dir=Path(__file__).resolve().parent))
