"""
Local CLI runner for the TheRevOps detector.

Usage:
    python cli.py <url>                  # full analysis incl. careers-page scan
    python cli.py <url> --no-careers     # skip careers-page scan (faster)
    python cli.py <url1> <url2> ...      # batch
"""
import json
import sys
from api.therevops import analyze


def main():
    args = [a for a in sys.argv[1:] if a]
    if not args:
        print("usage: python cli.py <url> [<url> ...] [--no-careers]")
        sys.exit(1)

    do_careers = "--no-careers" not in args
    urls = [a for a in args if not a.startswith("--")]

    for url in urls:
        print(f"\n=== {url} ===")
        result = analyze(url, do_careers_scan=do_careers)
        print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
