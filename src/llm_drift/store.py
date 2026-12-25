"""Append-only JSONL records, read back through DuckDB."""

import tempfile
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import duckdb

from . import ledger
from .models import Record, Target, storable

COLUMNS = {
    "str": "VARCHAR",
    "datetime": "TIMESTAMPTZ",
    "float": "DOUBLE",
    "int": "BIGINT",
    "list": "VARCHAR[]",
}
INTEGERS = {
    "input_tokens",
    "output_tokens",
    "reasoning_tokens",
    "cached_tokens",
    "seed",
    "check_version",
    "adapter_version",
    "max_output_tokens",
}
FLOATS = {"ttft_ms", "latency_ms", "cost_usd"}
MAX_AGE = timedelta(days=31)  # the workflows keep results for 30 days


def _column_type(name: str) -> str:
    if name == "ts":
        return COLUMNS["datetime"]
    if name == "failures":
        return COLUMNS["list"]
    if name in INTEGERS:
        return COLUMNS["int"]
    return COLUMNS["float"] if name in FLOATS else COLUMNS["str"]


def append(root: Path, record: Record) -> None:
    path = root / "records" / f"{record.run_id}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as handle:
        handle.write(record.model_dump_json() + "\n")


def load(roots: Iterable[Path], renamed: dict[str, str] | None = None) -> list[Record]:
    """Read every record, giving those of a renamed target its current name."""
    files = [str(f) for root in roots for f in sorted((root / "records").glob("*.jsonl"))]
    if not files:
        return []
    columns = {name: _column_type(name) for name in Record.model_fields}
    with duckdb.connect() as db:
        db.execute("SET TimeZone='UTC'")
        cursor = db.execute(
            "SELECT * FROM read_json(?, columns=?, format='newline_delimited') ORDER BY ts",
            [files, columns],
        )
        names = [d[0] for d in cursor.description]
        rows = cursor.fetchall()
    records = []
    for row in rows:
        data = dict(zip(names, row, strict=True))
        if isinstance(data["ts"], str):
            data["ts"] = datetime.fromisoformat(data["ts"])
        data["target"] = (renamed or {}).get(data["target"], data["target"])
        records.append(Record.model_validate(data))
    return records


def collect(
    incoming: Path,
    root: Path,
    targets: dict[str, Target],
    canaries: dict[str, str],
    by_folder: bool = False,
) -> int:
    """Copy records and settled reservations from other jobs into `root`.

    `canaries` maps the public canaries' hashes to their IDs. Replies to any other canary may
    be private. With `by_folder`, results for a model must be in its own `open-<name>` folder.
    Everything is checked before anything is written.
    """
    writes: dict[Path, str] = {}
    count = 0
    now = datetime.now(UTC)
    for path in sorted(incoming.rglob("records/*.jsonl")):
        records = [Record.model_validate_json(line) for line in path.read_text().splitlines()]
        for r in records:
            if r.target not in targets or r.run_id != path.stem or r.request_id:
                raise ValueError(f"unexpected record in {path.name}")
            if canaries.get(r.canary_hash) != r.canary_id:
                raise ValueError(f"{path.name}: {r.canary_id} is not a current public canary")
            # Each open-model job may only report on its own model.
            if by_folder and path.relative_to(incoming).parts[0] != f"open-{r.target}":
                raise ValueError(f"{path.name}: a record for {r.target} is in the wrong folder")
            if not timedelta(hours=-1) <= now - r.ts <= MAX_AGE:
                raise ValueError(f"{path.name}: a record has an unexpected date")
            if r.reply is not None:
                if not targets[r.target].publish_replies:
                    raise ValueError(f"{path.name}: replies from {r.target} are not published")
                if not storable(r.reply):
                    raise ValueError(f"{path.name}: a reply cannot be stored")
        text = "".join(r.model_dump_json() + "\n" for r in records)
        destination = root / "records" / path.name
        if not text or destination in writes:
            raise ValueError(f"{path.name} is empty or appears twice")
        # The same content is accepted, so that a failed job can be run again.
        if destination.exists() and destination.read_text() != text:
            raise ValueError(f"{path.name} would replace a stored file")
        writes[destination] = text
        count += len(records)
    entries = []
    for path in sorted(incoming.rglob("ledger/*.json")):
        entry = ledger.Reservation.model_validate_json(path.read_text())
        spent = {"usd": entry.usd, "settled": True}
        if ledger.read(root, entry.id).model_copy(update=spent) != entry:
            raise ValueError(f"unexpected reservation in {path.name}")
        entries.append(entry)
    # A value that DuckDB cannot read back would break every later command.
    with tempfile.TemporaryDirectory() as directory:
        trial = Path(directory)
        (trial / "records").mkdir()
        for destination, text in writes.items():
            (trial / "records" / destination.name).write_text(text)
        try:
            load([trial])
        except (duckdb.Error, ValueError) as e:
            raise ValueError(f"records cannot be read back: {type(e).__name__}") from None
    for destination, text in writes.items():
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(text)
    for entry in entries:
        ledger.write(root, entry)
    return count
