"""Compare one and two replays on copies of the refund example."""
from math import ceil
from pathlib import Path
import platform
import shutil
import sqlite3
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter_ns

from checks import witness


EXAMPLE = Path(__file__).resolve().parent / "examples" / "sqlite-refunds"
TARGET = {"002_reason.down.sql"}
REPEATS = 31


def measure(single, paired):
    # Warm up both paths. Verify the sample itself before measuring its cost.
    reference = {}
    samples = {single: [], paired: []}
    for root in samples:
        result, = witness.check(root, TARGET)
        runs = result.get("runs", [result])
        expected = [3] if root == single else [3, 4]
        if result["status"] != "pass" or [r["rows"]["refunds"]["after"] for r in runs] != expected:
            raise RuntimeError(f"Unexpected refund replay in {root.name}")
        reference[root] = result
    if reference[single] != reference[paired]["runs"][0]:
        raise RuntimeError("The two baseline replays disagree")

    for index in range(REPEATS):
        for root in ((single, paired) if index % 2 == 0 else (paired, single)):
            start = perf_counter_ns()
            result, = witness.check(root, TARGET)
            elapsed = perf_counter_ns() - start
            if result != reference[root]:
                raise RuntimeError(f"Inconsistent result for {root.name} on run {index + 1}")
            samples[root].append(elapsed / 1_000_000)
    for root, times in samples.items():
        p95 = sorted(times)[ceil(.95 * len(times)) - 1]
        print(f"{root.name:16} {len(times)} stable runs  median {median(times):.2f} ms  p95 {p95:.2f} ms")


if __name__ == "__main__":
    print(f"{platform.system()}  Python {platform.python_version()}  SQLite {sqlite3.sqlite_version}")
    with TemporaryDirectory() as tmp:
        single = shutil.copytree(EXAMPLE, Path(tmp) / "baseline",
                                 ignore=shutil.ignore_patterns("*.during.sql"))
        paired = shutil.copytree(EXAMPLE, Path(tmp) / "with-workload")
        measure(single, paired)
