"""Execute a single read-only query through the scoped database tool."""

import argparse
import csv
import json
from pathlib import Path

from channel import invoke


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--sql-file", type=Path, required=True)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--explain", action="store_true")
    args = parser.parse_args()
    result = invoke(tool="pg", sql=args.sql_file.read_text(encoding="utf-8-sig"), plan=args.explain)
    if args.output:
        if args.output.suffix.lower() == ".csv":
            with args.output.open("w", newline="", encoding="utf8") as f:
                writer = csv.writer(f)
                writer.writerow(result["columns"])
                writer.writerows(result["rows"])
        else:
            args.output.write_text(json.dumps(result, ensure_ascii=False), encoding="utf8")
        result["row_count"] = len(result.pop("rows"))
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
