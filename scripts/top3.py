"""Measure top-three session recall without printing queries or hits."""

import argparse
import re
import sqlite3
from pathlib import Path

from wadachi.dump import default_store
from wadachi.search import find, query


def questions(path):
    pairs = []
    with path.open(encoding="utf-8") as stream:
        for n, line in enumerate(stream, 1):
            if not line.strip():
                continue
            words, _, sid = line.strip().partition("\t")
            if not words.strip() or not re.fullmatch("s_[0-9a-f]{16}", sid):
                raise ValueError(f"line {n}: expected query, tab, full session id")
            pairs.append((words.split(), sid))
    if not pairs:
        raise ValueError("no questions")
    return pairs


def score(db, pairs):
    return sum(any(hit["session"] == sid for hit in find(db, words, limit=3)) for words, sid in pairs)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("questions", type=Path, help="UTF-8, one query and session id per line, tab-separated")
    parser.add_argument("--store", type=Path, default=default_store())
    args = parser.parse_args()
    try:
        pairs = questions(args.questions)
    except (OSError, UnicodeError):
        parser.error("cannot read question file as UTF-8")
    except ValueError as err:
        parser.error(str(err))
    try:
        right = query(args.store, lambda db: score(db, pairs))
    except (OSError, sqlite3.Error, ValueError, TypeError, KeyError, AttributeError, OverflowError):
        parser.error("cannot search, check questions and store")
    print(f"Top three: {right}/{len(pairs)} ({right / len(pairs):.1%})")


if __name__ == "__main__":
    main()
