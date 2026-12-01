"""Concierge-MVP CLI: run the Director on local files, write JSON + Markdown.

    python -m director.cli --brief brief.json --out out/ manual.pdf photo1.jpg \
        --url https://example.com/product
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
from pathlib import Path

from .ingest import build_corpus
from .planner import DirectionBrief, DirectorPlanner, storyboard_markdown


def main() -> None:
    ap = argparse.ArgumentParser(description="Run the LLM Director on local materials")
    ap.add_argument("files", nargs="*", type=Path)
    ap.add_argument("--brief", type=Path, required=True, help="DirectionBrief JSON")
    ap.add_argument("--url", action="append", default=[])
    ap.add_argument("--out", type=Path, default=Path("director-out"))
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")

    brief = DirectionBrief.model_validate_json(args.brief.read_text())
    corpus = build_corpus(args.files, args.url)
    print(f"Corpus: {len(corpus.chunks)} text chunks, {len(corpus.images)} images")
    planner = DirectorPlanner()
    boards = asyncio.run(planner.plan(corpus, brief))
    args.out.mkdir(parents=True, exist_ok=True)
    for lang, sb in boards.items():
        (args.out / f"storyboard.{lang}.json").write_text(sb.model_dump_json(indent=2))
        (args.out / f"storyboard.{lang}.md").write_text(storyboard_markdown(sb))
        print(f"[{lang}] {len(sb.modules)} modules, {sb.segment_count()} segments, "
              f"~{sb.est_seconds / 60:.1f} min, {len(sb.lexicon)} lexicon terms, "
              f"{len(sb.warnings)} warnings")
    print("Token usage:", json.dumps(planner.llm.usage))


if __name__ == "__main__":
    main()
