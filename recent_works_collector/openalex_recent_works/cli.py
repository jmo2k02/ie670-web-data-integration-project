"""Collect recent OpenAlex works, resume a collection, or export committed results."""

import argparse
import sys
from datetime import date
from pathlib import Path

import ijson

from .app import Options, collect


def main(argv: list[str] | None = None, *, project_dir: Path | None = None) -> int:
    root = project_dir.resolve() if project_dir is not None else Path.cwd()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--authors", type=Path,
                        help="Original OpenAlex author JSON; required on first run only")
    parser.add_argument("--output-dir", type=Path, default=root / "outputs/recent_works",
                        help="Collection folder to create or resume; copy this whole folder for handoff")
    parser.add_argument("--env-file", type=Path, default=root / ".env",
                        help="Your own credentials file; never included in the saved collection")
    parser.add_argument("--as-of", type=date.fromisoformat, metavar="YYYY-MM-DD",
                        help="Upper date cutoff: today on first run; saved cutoff on resume")
    parser.add_argument("--years", type=int, help="Year window: default 10, then frozen in the collection")
    parser.add_argument("--max-works", type=int, help="Per-author publication cap: default 50, maximum 100")
    parser.add_argument("--max-new-authors", type=int,
                        help="Stop after this many NEW successful author results; completed authors are skipped")
    parser.add_argument("--start", type=int, default=1, help="First author position, one-based and inclusive")
    parser.add_argument("--end", type=int, help="Last author position, one-based and inclusive")
    parser.add_argument("--export-only", action="store_true", help="Rebuild combined JSON without API calls or a key")
    try:
        args = parser.parse_args(argv)
        result = collect(Options(
            output_dir=args.output_dir, authors_path=args.authors, env_file=args.env_file,
            as_of=args.as_of, years=args.years, max_works=args.max_works,
            start=args.start, end=args.end, max_new_authors=args.max_new_authors,
            export_only=args.export_only,
        ))
    except SystemExit as error:
        return int(error.code)
    except (ValueError, OSError, KeyError, TypeError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 2
    except ijson.JSONError:
        print("Error: the input is not a complete valid author JSON array", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("Interrupted. Resume with the same output folder; completed author files are retained.", file=sys.stderr)
        return 130
    if result["status"] == "interrupted":
        return 130
    return 2 if result["status"] in {"stopped_api_error", "stopped_error", "completed_with_errors"} else 0
