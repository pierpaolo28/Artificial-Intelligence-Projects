"""CLI entrypoint for the webhook event ledger."""
from __future__ import annotations

import argparse
import sys

from ledger import process_events


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Process JSONL webhook events into a ledger.")
    parser.add_argument("input_path")
    parser.add_argument("output_path")
    parser.add_argument("--strict", action="store_true", help="Exit non-zero if malformed lines are encountered.")
    args = parser.parse_args(argv)
    process_events(args.input_path, args.output_path, strict=args.strict)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
