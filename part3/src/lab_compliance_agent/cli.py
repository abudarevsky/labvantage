"""Command line interface for one local SOP question."""

from __future__ import annotations

import argparse
import json

from .agent import run_query


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--query", required=True, help="question about the supplied SOPs")
    parser.add_argument("--tenant", required=True, help="expected tenant ID, checked against the configured tenant")
    args = parser.parse_args()
    output = run_query(args.query, tenant_id=args.tenant)
    print(json.dumps(output, ensure_ascii=False, indent=2))
    return 1 if output["status"] == "error" else 0


if __name__ == "__main__":
    raise SystemExit(main())
