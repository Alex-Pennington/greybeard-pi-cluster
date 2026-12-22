"""Partition expensive public recipes without splitting a receiver's audio or state."""

from plan import get_row, observations, require


def parts(row, lane):
    """Return the exact ordered profile/variant list assigned to each worker task."""
    require(lane in ("public", "reference"), "unknown lane")
    pairs = observations(row, lane)
    if not pairs:
        return []
    key = row["id"]
    if lane == "reference" or len(pairs) <= 10:
        return [(key, pairs)]
    # Keep KG7HF, the controls and the primary short contrast together.
    # Never break an MF/ML pair or shorten the capture.
    require(len(pairs) == 26, "unexpected study panel")
    return [(key + "-a", pairs[:8]), (key + "-b", pairs[8:16]), (key + "-c", pairs[16:])]


def assignments(rows, lane):
    return [(task, row) for row in rows for task, _ in parts(row, lane)]


def public_task(task_id, seed, folder, ledger=None):
    """Resolve a part only through the pinned ledger. Reject aliases and wrong seeds."""
    key = task_id.partition("-")[0]
    row = get_row(key, seed, folder) if ledger is None else ledger[key]
    require(row["id"] == key and str(row["seed"]) == str(seed), "task identity and seed")
    for task, pairs in parts(row, "public"):
        if task == task_id:
            return row, pairs
    raise ValueError("unassigned public task")
