"""Render a Word report with local Excel details and optionally publish authorized outputs."""

import argparse
import json
from pathlib import Path

from channel import invoke


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["validate", "publish"])
    parser.add_argument("--input", type=Path, required=True)
    args = parser.parse_args()
    result = invoke(
        tool="sheet", action=args.action, book=json.loads(args.input.read_text(encoding="utf-8-sig"))
    )
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
