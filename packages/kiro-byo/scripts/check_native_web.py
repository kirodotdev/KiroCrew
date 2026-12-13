#!/usr/bin/env python3
"""Explicit operator smoke test; sends the supplied query to configured services."""
import argparse
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from kiro_byo.web_tools import SafeWebClient, WebToolError

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('query')
parser.add_argument('--language', default='auto')
parser.add_argument('--freshness', choices=['any', 'day', 'week', 'month', 'year'], default='any')
args = parser.parse_args()
try:
    print(SafeWebClient().search(args.query, max_results=3, language=args.language, freshness=args.freshness))
except WebToolError as exc:
    print(str(exc), file=sys.stderr)
    raise SystemExit(1)
