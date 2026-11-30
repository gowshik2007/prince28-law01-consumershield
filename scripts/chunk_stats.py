"""Measure your chunks, inspect samples, and report oversized chunks.

uv run python scripts/chunk_stats.py
    Statistics for every strategy -> NOTES.md

uv run python scripts/chunk_stats.py --spot 5
    5 random chunks of your strategy

uv run python scripts/chunk_stats.py --oversized
    Show the 25 largest chunks above the token limit
"""

import argparse
import asyncio
import sys
from pathlib import Path

from sqlalchemy import select

from consumershield.config import get_settings
from consumershield.db.chunks import BUCKETS, ChunkRepository
from consumershield.db.models import Chunk, Document
from consumershield.db.session import make_engine, make_sessionmaker
from consumershield.ingest.chunk import STRATEGIES

START, END = "<!-- chunks:start -->", "<!-- chunks:end -->"

ROWS = [
    ("Documents", "documents"),
    ("Chunks", "chunks"),
    ("Parents (bigger context)", "parents"),
    ("Tokens in all chunks", "tokens"),
    ("Smallest", "min"),
    ("10% are below", "p10"),
    ("Median", "median"),
    ("90% are below", "p90"),
    ("Largest", "max"),
    ("Tiny (under 20 tokens)", "tiny"),
    ("Over the limit", "over"),
    ("Exact duplicates", "duplicates"),
]


def table(stats: list[dict], limit: int) -> str:
    head = "| | " + " | ".join(s["strategy"] for s in stats) + " |"
    lines = [head, "|---|" + "---|" * len(stats)]

    for label, key in ROWS:
        lines.append(f"| {label} | " + " | ".join(f"{s[key]:,}" for s in stats) + " |")

    cells = " | ".join(s["biggest"].replace("|", "/") for s in stats)
    lines.append(f"| Document with most chunks | {cells} |")

    kinds = sorted({kind for s in stats for kind in s["kinds"]})

    for kind in kinds:
        cells = " | ".join(f"{s['kinds'].get(kind, 0):,}" for s in stats)
        lines.append(f"| of kind `{kind}` | {cells} |")

    lines += [
        "",
        f"Chunk limit: {limit} tokens. Histogram (tokens: chunks):",
        "",
        "```",
    ]

    edges = [*BUCKETS, None]

    for s in stats:
        lines.append(s["strategy"])
        top = max(s["histogram"]) or 1

        for low, high, count in zip(edges, edges[1:], s["histogram"], strict=False):
            label = f"{low}-{high - 1}" if high else f"{low}+"
            lines.append(f"  {label:>9} {'#' * round(30 * count / top):<30} {count}")

    return "\n".join(lines)


def write_notes(path: Path, block: str) -> None:
    text = path.read_text(encoding="utf-8") if path.exists() else "# Notes\n"
    body = f"{START}\n{block}\n{END}"

    if START in text and END in text:
        text = text[: text.index(START)] + body + text[text.index(END) + len(END) :]
    else:
        text = text.rstrip("\n") + "\n\n## D11 · Chunking: two strategies\n\n" + body + "\n"

    path.write_text(text, encoding="utf-8")


async def show_oversized(session, limit: int, count: int) -> None:
    stmt = (
        select(
            Chunk.id,
            Chunk.tokens,
            Chunk.kind,
            Chunk.page_no,
            Chunk.page_end,
            Chunk.headings,
            Chunk.text,
            Document.title,
        )
        .join(Document, Document.id == Chunk.document_id)
        .where(
            Chunk.strategy == "structure",
            Chunk.kind != "parent",
            Chunk.tokens > limit,
        )
        .order_by(Chunk.tokens.desc())
        .limit(count)
    )

    rows = (await session.execute(stmt)).all()

    print(f"\nLargest structure chunks above {limit} tokens")
    print(f"Showing up to {count} chunks.\n")

    if not rows:
        print("No oversized structure chunks found.")
        return

    for row in rows:
        headings = " > ".join(row.headings or []) or "(no heading)"
        page_range = (
            str(row.page_no) if row.page_no == row.page_end else f"{row.page_no}-{row.page_end}"
        )

        print("=" * 78)
        print(f"Chunk ID: {row.id} | Tokens: {row.tokens} | Kind: {row.kind}")
        print(f"Document: {row.title}")
        print(f"Page: {page_range}")
        print(f"Headings: {headings}")
        print("-" * 78)
        print((row.text or "")[:700])
        print()


async def main_async(args: argparse.Namespace) -> int:
    settings = get_settings()
    limit = settings.chunk_tokens
    engine = make_engine(settings)

    try:
        async with make_sessionmaker(engine)() as session:
            if args.oversized:
                await show_oversized(session, limit, args.count)
                return 0

            repo = ChunkRepository(session)

            if args.spot:
                strategy = args.strategy or settings.chunk_strategy

                for row in await repo.sample(strategy, args.spot, args.seed):
                    path = " > ".join(row["headings"]) or "(no heading)"

                    print(
                        f"\n{'=' * 78}\nchunk {row['id']} · {row['kind']} · {row['tokens']} tokens"
                    )
                    print(f"{row['document']} · page {row['page']} · {path}\n{'-' * 78}")
                    print(row["text"][:1200])

                return 0

            stats = [await repo.stats(name, limit) for name in sorted(STRATEGIES)]

    finally:
        await engine.dispose()

    stats = [s for s in stats if s["chunks"]]

    if not stats:
        print(
            "No chunks yet. Run: uv run python scripts/chunk_corpus.py",
            file=sys.stderr,
        )
        return 1

    block = table(stats, limit)
    print(block)
    write_notes(Path(args.notes), block)
    print(f"\nWritten to {args.notes} between the chunks markers.")

    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument(
        "--spot",
        type=int,
        default=0,
        help="print this many random chunks",
    )
    parser.add_argument("--strategy", choices=sorted(STRATEGIES))
    parser.add_argument("--seed", type=int, default=11)
    parser.add_argument("--notes", default="NOTES.md")
    parser.add_argument(
        "--oversized",
        action="store_true",
        help="show the largest structure chunks above the token limit",
    )
    parser.add_argument(
        "--count",
        type=int,
        default=25,
        help="number of oversized chunks to display (default: 25)",
    )

    return asyncio.run(main_async(parser.parse_args()))


if __name__ == "__main__":
    sys.exit(main())
