"""Cut every parsed document into chunks and store them in the chunks table.

uv run python scripts/chunk_corpus.py
    the strategy from CHUNK_STRATEGY

uv run python scripts/chunk_corpus.py --strategy fixed
    the other one, side by side

uv run python scripts/chunk_corpus.py --rebuild --tokens 300
    again, with another size

Safe to stop and run again: a document that already has chunks of that
strategy is skipped (unless you say --rebuild). No model is called.
"""

import argparse
import asyncio
import sys
import time

from consumershield.config import get_settings
from consumershield.db.chunks import ChunkRepository
from consumershield.db.session import make_engine, make_sessionmaker
from consumershield.ingest.chunk import STRATEGIES, chunk_pages


async def main_async(args: argparse.Namespace) -> int:
    settings = get_settings()
    strategy = args.strategy or settings.chunk_strategy
    size = args.tokens or settings.chunk_tokens
    overlap = settings.chunk_overlap if args.overlap is None else args.overlap

    engine = make_engine(settings)
    started = time.perf_counter()
    documents = 0
    chunks = 0

    try:
        async with make_sessionmaker(engine)() as session:
            repo = ChunkRepository(session)
            todo = await repo.todo(strategy, rebuild=args.rebuild)

            print(
                f"Starting {strategy} chunking: {len(todo)} document(s) to process.",
                flush=True,
            )

            for index, document in enumerate(todo, start=1):
                doc_started = time.perf_counter()
                print(
                    f"[{index}/{len(todo)}] Processing: {document.title}",
                    flush=True,
                )

                pages = await repo.pages(document.id)
                print(
                    f"    Loaded {len(pages)} page(s). Creating chunks...",
                    flush=True,
                )

                pieces = chunk_pages(pages, strategy, size, overlap)
                print(
                    f"    Created {len(pieces)} chunk piece(s). Saving to database...",
                    flush=True,
                )

                saved = await repo.replace(document, strategy, pieces)
                chunks += saved
                documents += 1

                print(
                    f"    Saved {saved} chunk(s) in {time.perf_counter() - doc_started:.1f} s.",
                    flush=True,
                )

    finally:
        await engine.dispose()

    seconds = time.perf_counter() - started
    print(
        f"{strategy}: {documents} document(s) -> {chunks} chunk(s) in {seconds:.1f} s",
        flush=True,
    )

    if not documents:
        print(
            "Nothing to do: every document has chunks of this strategy. --rebuild cuts again.",
            flush=True,
        )

    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--strategy", choices=sorted(STRATEGIES))
    parser.add_argument(
        "--tokens",
        type=int,
        help="chunk size in tokens (default: CHUNK_TOKENS)",
    )
    parser.add_argument(
        "--overlap",
        type=int,
        help="overlap in tokens (fixed strategy)",
    )
    parser.add_argument(
        "--rebuild",
        action="store_true",
        help="cut every document again",
    )
    return asyncio.run(main_async(parser.parse_args()))


if __name__ == "__main__":
    sys.exit(main())
