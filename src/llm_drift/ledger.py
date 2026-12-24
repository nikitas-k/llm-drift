"""Spend reservations, one file each.

The worst-case cost is written before any call and replaced by the actual cost
afterwards, so a crash or a lost result overcounts spend instead of undercounting it.
"""

import fcntl
import os
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from pydantic import Field

from .models import RUN_ID, Strict


class Reservation(Strict):
    id: str = Field(pattern=RUN_ID)
    targets: list[str]
    canaries: list[str] = []  # empty means all
    repeats: int | None = Field(default=None, ge=1)  # set for a calibration
    usd: float = Field(ge=0)
    settled: bool = False


def new_id(now: datetime) -> str:
    return f"{now.astimezone(UTC):%Y%m%dT%H%M%SZ}-{uuid.uuid4().hex[:6]}"


@contextmanager
def _locked(root: Path):
    directory = root / "ledger"
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / ".lock").open("w") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield directory


def write(root: Path, entry: Reservation) -> None:
    path = root / "ledger" / f"{entry.id}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(entry.model_dump_json() + "\n")
    os.replace(temporary, path)


def read(root: Path, reservation_id: str) -> Reservation:
    path = root / "ledger" / f"{reservation_id}.json"
    if not path.is_file():
        raise ValueError(f"no reservation {reservation_id}")
    return Reservation.model_validate_json(path.read_text())


def month_spend(root: Path, now: datetime) -> float:
    files = (root / "ledger").glob(f"{now.astimezone(UTC):%Y%m}*.json")
    return sum(Reservation.model_validate_json(f.read_text()).usd for f in files)


def reserve(
    root: Path,
    cap: float,
    worst_case: float,
    targets: list[str],
    now: datetime,
    canaries: list[str] | None = None,
    repeats: int | None = None,
) -> Reservation | None:
    """Reserve the worst case or whatever is left of the cap. None if nothing is left."""
    with _locked(root):
        usd = min(worst_case, cap - month_spend(root, now))
        if usd <= 0:
            return None
        entry = Reservation(
            id=new_id(now), targets=targets, canaries=canaries or [], repeats=repeats, usd=usd
        )
        write(root, entry)
        return entry


def settle(root: Path, entry: Reservation, usd: float) -> None:
    write(root, entry.model_copy(update={"usd": max(usd, 0.0), "settled": True}))
