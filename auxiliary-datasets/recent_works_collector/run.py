"""Run the standalone collector with the active Python 3.11+ environment."""

from pathlib import Path

from openalex_recent_works.cli import main

if __name__ == "__main__":
    raise SystemExit(main(project_dir=Path(__file__).resolve().parent))
