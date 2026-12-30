"""Rollback Witness. Run from a repository root with Python 3.11+."""
import argparse
from collections import Counter, defaultdict
from contextlib import closing
from itertools import zip_longest
import json
import os
from pathlib import Path
import re
import sqlite3 as sql
import subprocess
import sys
import time
from typing import NamedTuple

PATTERN = re.compile(r"^(\d+)(?:[_-][^/]+)?\.(up|down|witness|during)\.sql$")
DIRECTORY = re.compile(r"^(\d{4}-\d{2}-\d{2}-\d{6}|\d+)(?:_[^/]+)?$")
ROLE = re.compile(r"^(up|down|witness|during)\.sql$")
DIALECT = re.compile(r"(?im)^\s*--\s*dialect\s*:\s*sqlite\b|^\s*pragma\s+foreign_keys\b|\bAUTOINCREMENT\b|\bWITHOUT\s+ROWID\b")
IGNORE = {".git", ".chainguard", "node_modules", ".venv", "vendor", "__pycache__", ".witness"}
MAX_BYTES = 512_000
MAX_ROWS = 10000
MAX_STEPS = 600
MAX_PROBES = 9
MAX_PROBES_TOTAL = 48
EXIT = {"pass": 0, "fail": 1, "error": 2}


class Problem(Exception):
    """An invalid migration, incomplete rehearsal, or data mismatch."""


def quote(name):
    return '"' + name.replace('"', '""') + '"'


def guard(action, arg, value, database, source):
    """The migration can modify only the temporary in-memory schema."""
    if action in (sql.SQLITE_ATTACH, sql.SQLITE_DETACH, sql.SQLITE_CREATE_VTABLE,
                  sql.SQLITE_DROP_VTABLE, sql.SQLITE_SAVEPOINT):
        return sql.SQLITE_DENY
    if action == sql.SQLITE_FUNCTION and (value or "").lower() in {
            "load_extension", "writefile", "readfile", "fts3_tokenizer"}:
        return sql.SQLITE_DENY
    if action == sql.SQLITE_PRAGMA:
        key = arg.lower()
        if key == "foreign_keys" and (value or "on").lower() in {"1", "on", "true", "yes"}:
            return sql.SQLITE_OK
        if key not in {"table_xinfo", "foreign_key_list", "index_list", "index_xinfo",
                       "integrity_check", "foreign_key_check"}:
            return sql.SQLITE_DENY
    return sql.SQLITE_OK


def workload_guard(action, arg, value, database, source):
    """Keep the normal guards and allow application writes only in main."""
    if guard(action, arg, value, database, source) != sql.SQLITE_OK:
        return sql.SQLITE_DENY
    if action in (sql.SQLITE_INSERT, sql.SQLITE_UPDATE, sql.SQLITE_DELETE):
        if database == "main" and not (arg or "").lower().startswith("sqlite_"):
            return sql.SQLITE_OK
    elif action in (sql.SQLITE_READ, sql.SQLITE_SELECT, sql.SQLITE_FUNCTION,
                    sql.SQLITE_RECURSIVE, sql.SQLITE_TRANSACTION):
        return sql.SQLITE_OK
    return sql.SQLITE_DENY


def database():
    db = sql.connect(":memory:", isolation_level=None)
    db.executescript("PRAGMA foreign_keys=ON; PRAGMA trusted_schema=OFF;"
                     "PRAGMA temp_store=MEMORY; PRAGMA max_page_count=2048;")
    db.setlimit(sql.SQLITE_LIMIT_LENGTH, 1_000_000)
    db.setlimit(sql.SQLITE_LIMIT_ATTACHED, 0)
    db.setlimit(sql.SQLITE_LIMIT_COLUMN, 256)
    db.setlimit(sql.SQLITE_LIMIT_SQL_LENGTH, MAX_BYTES)
    db.setlimit(sql.SQLITE_LIMIT_WORKER_THREADS, 0)
    db.set_authorizer(guard)
    deadline = time.monotonic() + 12
    db.set_progress_handler(lambda: int(time.monotonic() > deadline), 4000)
    return db


def statements(text):
    """Skip leading comments for line attribution. SQLite splits trigger bodies."""
    trivia = re.compile(r"\s+|;+|--[^\n]*|/\*.*?(?:\*/|\Z)", re.S)
    offset, line = 0, 1
    while offset < len(text):
        skip = trivia.match(text, offset)
        if skip:
            line += text.count("\n", offset, skip.end())
            offset = skip.end()
            continue
        end = text.find(";", offset)
        while end >= 0 and not sql.complete_statement(text[offset:end + 1]):
            end = text.find(";", end + 1)
        end = len(text) if end < 0 else end + 1
        yield line, text[offset:end]
        line += text.count("\n", offset, end)
        offset = end


def read(path):
    if path.is_symlink() or path.stat().st_size > MAX_BYTES:
        raise Problem("Refusing a symbolic link or SQL file larger than 512 kB.")
    return path.read_text(encoding="utf-8-sig")


def tables(db):
    return [row[0] for row in db.execute(
        "SELECT name FROM sqlite_schema WHERE type='table' "
        "AND name NOT GLOB 'sqlite_*' ORDER BY name")]


def sequences(db):
    """Read SQLite's AUTOINCREMENT counters without logging any ID values."""
    if not db.execute("SELECT 1 FROM main.sqlite_schema WHERE name='sqlite_sequence'").fetchone():
        return {}
    result = {}
    for name, counter in db.execute("SELECT name, seq FROM main.sqlite_sequence"):
        if not isinstance(name, str) or name in result or type(counter) is not int:
            raise Problem("Invalid or duplicate AUTOINCREMENT state. Check sqlite_sequence.")
        result[name] = counter
    return result


def retired_ids(db, definitions):
    """Track only high-water marks above the largest surviving integer key."""
    tracked = {}
    for name, counter in sequences(db).items():
        if ("table", name) not in definitions:
            continue
        cols = definitions["table", name][0]
        pk = next((col[1] for col in cols if col[5] == 1 and col[2].upper() == "INTEGER"), None)
        if pk is None:
            continue
        largest, = db.execute(f"SELECT max({quote(pk)}) FROM main.{quote(name)}").fetchone()
        if counter > max(0, largest or 0):
            tracked[name] = counter
    return tracked


def schema(db):
    """Column, key, index, view, trigger and table constraint definitions."""
    meta = {}
    for name in tables(db):
        q = quote(name)
        meta["table", name] = (list(db.execute(f"PRAGMA table_xinfo({q})")),
                               sorted(db.execute(f"PRAGMA foreign_key_list({q})")))
        for _, idx, unique, origin, partial in db.execute(f"PRAGMA index_list({q})"):
            meta["index", idx] = (unique, origin, partial,
                                  list(db.execute(f"PRAGMA index_xinfo({quote(idx)})")))
    for kind, name, definition in db.execute(
            "SELECT type,name,sql FROM sqlite_schema WHERE name NOT GLOB 'sqlite_*' AND sql IS NOT NULL"):
        # Keep literal contents intact while ignoring harmless whitespace and
        # SQLite's automatic quoting of a table name during a rename.
        tokens = re.findall(r"""'(?:''|[^'])*'|"(?:""|[^"])*"|\w+|[^\s]""", definition)
        if kind == "table" and len(tokens) > 2 and tokens[2] == quote(name):
            tokens[2] = name
        meta["definition", kind + " " + name] = tokens
    return meta


def snapshot(db, projection=None):
    """A multiset preserves duplicates, storage types and NULLs without row order."""
    result = {}
    n = 0
    for name in tables(db):
        cols = "*"
        if projection is not None:
            if name not in projection:
                continue
            available = {r[1] for r in db.execute(f"PRAGMA main.table_xinfo({quote(name)})")}
            if not set(projection[name]).issubset(available):
                continue
            cols = ",".join(map(quote, projection[name]))
        bag = Counter()
        for row in db.execute(f"SELECT {cols} FROM main.{quote(name)}"):
            n += 1
            if n > MAX_ROWS:
                raise Problem("Fixture exceeds the 10,000-row rehearsal limit.")
            bag[tuple((type(v).__name__, v) for v in row)] += 1
        result[name] = bag
    return result


def synthetic(db):
    """Try two distinct rows per table, visiting referenced tables first."""
    pending = tables(db)
    originals = set(pending)
    samples = {}
    skipped = []
    while pending:
        eligible = [t for t in pending if not any(
            fk[2] in pending and fk[2] != t
            for fk in db.execute(f"PRAGMA foreign_key_list({quote(t)})"))]
        if not eligible:
            skipped.extend(pending)
            break
        for name in eligible:
            pending.remove(name)
            q = quote(name)
            cols = [r for r in db.execute(f"PRAGMA table_xinfo({q})") if not r[6]]
            keys = list(db.execute(f"PRAGMA foreign_key_list({q})"))
            pk = next((r[1] for r in cols if r[5] == 1), None)
            for k in (1, 2):
                values = {}
                for j, (_, col, kind, _, _, _, _) in enumerate(cols):
                    num = k * 100 + j
                    kind = kind.upper()
                    value = num
                    if any(t in kind for t in ("TEXT", "CHAR", "CLOB")):
                        value = f"w{k}_{j}"
                    elif "BLOB" in kind:
                        value = bytes([k, j])
                    elif any(t in kind for t in ("REAL", "FLOAT", "DOUBLE")):
                        value = num + .25
                    values[col] = value
                for _, _, target, local, remote, *_ in keys:
                    if target == name:
                        values[local] = values.get(remote or pk)
                    elif target in samples:
                        parent, default_key = samples[target]
                        values[local] = parent.get(remote or default_key)
                names = ",".join(map(quote, values))
                marks = ",".join("?" for _ in values)
                try:
                    db.execute(f"INSERT INTO {q} ({names}) VALUES ({marks})", tuple(values.values()))
                    samples.setdefault(name, (values, pk))
                except sql.IntegrityError:
                    continue
            if name not in samples and db.execute(f"SELECT 1 FROM {q} LIMIT 1").fetchone() is None:
                skipped.append(name)
    if originals and skipped:
        raise Problem("Cannot populate " + ", ".join(skipped) +
                      ". Supply a matching .witness.sql fixture for this version.")


def integrity(db):
    if db.in_transaction:
        raise Problem("Migration left an open transaction. End it explicitly.")
    if db.execute("PRAGMA foreign_key_check").fetchone():
        raise Problem("Foreign-key violations remain after this script.")
    if db.execute("PRAGMA integrity_check").fetchone() != ("ok",):
        raise Problem("SQLite integrity check failed.")


class Write(NamedTuple):
    operation: str
    table: str
    column: str | None
    command: str
    edge: str | None = None


def row_targets(rows, table, keys):
    """Choose complete keys in declared order without embedding fixture values."""
    fields = [quote(col[1]) for col in keys]
    present = " AND ".join(f"{field} IS NOT NULL" for field in fields)
    source = f" FROM {table} WHERE {present}"
    if len(keys) == 1:
        pk = fields[0]
        target = f"{source} ORDER BY {pk} LIMIT 1"
        yield None, f" WHERE {pk} = (SELECT {pk}{target})", target
        return

    # A nullable SQLite key can occur more than once. Skip partial keys and
    # avoid counting the same row twice when only one complete key exists.
    # The original snapshot stores each cell as (type name, value). Column
    # ids index these cells, while PK positions determine the sort order.
    size = sum(1 for row in rows if all(row[key[0]][1] is not None for key in keys))
    selected = ", ".join(fields)
    binary = [f"{field} COLLATE BINARY" for field in fields]
    # Use the upper middle for even sizes. Only the rank enters the SQL.
    # The upgrade must preserve the original rows before a probe can run.
    samples = [("first", "ASC", 0), ("last", "DESC", 0), ("middle", "ASC", size // 2)]
    for edge, direction, offset in samples[:size]:
        order = ", ".join(f"{field} {direction}" for field in binary)
        target = f"{source} ORDER BY {order} LIMIT 1"
        if offset:
            target += f" OFFSET {offset}"
        where = f" WHERE ({', '.join(binary)}) = (SELECT {selected}{target})"
        yield edge, where, target


def candidates(before, definitions):
    """Yield single-statement writes using only identifiers and fixed expressions."""
    by_table = []
    for (kind, name), meta in definitions.items():
        if kind != "table":
            continue
        cols, references = meta
        keys = sorted((col for col in cols if col[5]), key=lambda col: col[5])
        if not keys:
            continue
        table = quote(name)
        targets = list(row_targets(before[name], table, keys))
        if not targets:
            continue
        foreign = {fk[3].casefold() for fk in references}
        writable = [col for col in cols if not col[5] and not col[6]]
        attempts = []
        for _, column, storage, *_ in writable:
            if column.casefold() in foreign:
                continue
            field = quote(column)
            storage = storage.upper()
            if any(token in storage for token in ("INT", "REAL", "NUM", "DEC", "FLOA", "DOUB")):
                expr = f"{field} + 1"
            elif any(token in storage for token in ("TEXT", "CHAR", "CLOB")):
                expr = f"{field} || '_rw'"
            else:
                continue
            for edge, where, _ in targets:
                command = f"UPDATE {table} SET {field} = {expr}{where};"
                attempts.append(Write("update", name, column, command, edge))
        if len(keys) == 1 and keys[0][2].upper() == "INTEGER":
            fields = ", ".join(quote(col[1]) for col in writable)
            tail = f"({fields}) SELECT {fields}{targets[0][2]}" if fields else "DEFAULT VALUES"
            attempts.insert(1, Write("insert", name, None, f"INSERT INTO {table} {tail};"))
        # With three ranks, give each column a turn before repeating a column.
        # Six edits cover two full columns and leave room for all three deletes.
        # Smaller key sets keep their existing operation order.
        delete_at = 2
        if len(targets) == 3:
            ranks = {edge: i for i, (edge, _, _) in enumerate(targets)}
            attempts.sort(key=lambda write: ranks[write.edge])
            delete_at = 6
        for index, (edge, where, _) in enumerate(targets):
            attempts.insert(delete_at + index, Write("delete", name, None, f"DELETE FROM {table}{where};", edge))
        by_table.append(attempts)
    # Give other tables a chance before trying a second write on the first.
    for round_ in zip_longest(*by_table):
        yield from (plan for plan in round_ if plan)


def replay(history, pair, root, scenario, *, plans=None, probe=None):
    file, line, stage = pair["up"], 1, "baseline"
    stem = file.parent if file.name == "up.sql" else file.with_name(file.name[:-7])
    out = dict(status="pass", path=file.relative_to(root).as_posix(), line=1,
               version=stem.name, migration=stem.relative_to(root).as_posix(),
               rows={}, issues=[], stage=stage, scenario=scenario)
    if probe:
        out["probe"] = dict(operation=probe.operation, table=probe.table, column=probe.column)
        if probe.edge:
            out["probe"]["edge"] = probe.edge
    steps = 0
    with closing(database()) as db:
        def run(path, phase, observe=None):
            nonlocal file, line, stage, steps
            file, line, stage = path, 1, phase
            for line, statement in statements(read(path)):
                steps += 1
                if steps > MAX_STEPS:
                    raise Problem("Exceeded the rehearsal statement limit.")
                cursor = db.execute(statement)
                if phase == "during" and cursor.description is not None:
                    raise Problem("Workloads accept data changes without result sets.")
                cursor.close()
                if observe:
                    observe(path, line)
            if phase != "during":
                integrity(db)

        try:
            for earlier in history:
                run(earlier, "baseline")
            stage, file, line = "fixture", pair["up"], 1
            if "witness" in pair:
                run(pair["witness"], "fixture")
                out["seed"] = "fixture"
            else:
                synthetic(db)
                integrity(db)
                out["seed"] = "generated"
            before, definitions = snapshot(db), schema(db)
            if before and any(not bag for bag in before.values()):
                raise Problem("An empty baseline table would hide data loss. Populate it in the fixture.")
            locations = {}
            counters = retired_ids(db, definitions)
            counter_locations = {}
            # A new column changes tuple width, even when every old value is
            # preserved. Trace only the baseline columns until the final diff.
            projection = {name: [r[1] for r in definitions["table", name][0]]
                          for name in before}

            def trace(path, number):
                live = snapshot(db, projection)
                for name, original in before.items():
                    if live.get(name) == original:
                        locations.pop(name, None)
                    else:
                        locations.setdefault(name, (path, number, stage))
                if counters:
                    current = sequences(db)
                    for name, limit in counters.items():
                        if current.get(name, 0) >= limit:
                            counter_locations.pop(name, None)
                        else:
                            counter_locations.setdefault(name, (path, number, stage))

            if scenario in {"workload", "probe"}:
                # The quiet replay checks upgrade loss independently. Take the
                # second checkpoint after the new release has accepted writes.
                run(pair["up"], "up")
                if db.execute("SELECT 1 FROM sqlite_temp_schema WHERE type IN ('view','table')").fetchone():
                    raise Problem("Remove temporary tables and views before the workload.")
                upgraded = snapshot(db, projection)
                if not projection or set(upgraded) != set(projection):
                    raise Problem("Workload requires every original table and column after upgrade.")
                if upgraded != before:
                    raise Problem("Upgrade changes original row values. Cannot infer how to translate later writes.")
                db.set_authorizer(workload_guard)
                try:
                    if probe:
                        stage = "probe"
                        if steps >= MAX_STEPS:
                            raise Problem("Exceeded the rehearsal statement limit.")
                        steps += 1
                        try:
                            with closing(db.execute(probe.command)) as cursor:
                                if cursor.rowcount > 1:
                                    raise Problem("Generated write affected multiple primary keys.")
                        except sql.IntegrityError:
                            return {"skipped": "constraint"}
                    else:
                        run(pair["during"], "during")
                finally:
                    db.set_authorizer(guard)
                integrity(db)
                before = snapshot(db, projection)
                counters = retired_ids(db, definitions)
                if probe and before == upgraded:
                    return {"skipped": "unchanged"}
            else:
                run(pair["up"], "up", trace)
                if plans is not None and before and not locations and not db.execute(
                        "SELECT 1 FROM sqlite_temp_schema WHERE type IN ('view','table')").fetchone():
                    plans.extend(candidates(before, definitions))
            run(pair["down"], "down", trace)
            after, restored = snapshot(db), schema(db)
            out["integrity"] = "ok"
            for name, original in before.items():
                current = after.get(name, Counter())
                lost, added = (original - current).total(), (current - original).total()
                out["rows"][name] = dict(before=original.total(), after=current.total(),
                                         removed=lost, added=added)
                if lost or added:
                    where, number, phase = locations.get(name, (file, line, stage))
                    hint = "Preserve the original column values and duplicate rows during the copy."
                    if lost and not added:
                        hint = ("Check cascading deletes and filters. Prefer an in-place ALTER TABLE "
                                "when possible, or preserve and restore dependent rows.")
                    code = "row_change" if lost and added else "missing" if lost else "unexpected"
                    if scenario in {"workload", "probe"}:
                        hint = {
                            "row_change": "Retain current values and parent keys instead of older versions.",
                            "missing": "Keep writes made after deployment. Avoid restoring an old snapshot.",
                            "unexpected": "Check whether rollback restored rows deleted after deployment.",
                        }[code]
                    out["issues"].append(dict(path=where.relative_to(root).as_posix(), line=number,
                        stage=phase, code=code, table=name, message=f"{name}: {lost} row(s) missing, "
                        f"{added} unexpected after rollback. " + hint))
            for name, (where, number, phase) in counter_locations.items():
                # When rows or columns differ, report that drift instead of inferring
                # the next ID from a baseline that no longer represents this table.
                if (before[name] != after.get(name)
                        or definitions["table", name] != restored.get(("table", name))):
                    continue
                out["issues"].append(dict(path=where.relative_to(root).as_posix(), line=number,
                    stage=phase, table=name, code="sequence_regression",
                    message=f"{name}: AUTOINCREMENT moved backwards. The next insert can reuse "
                            "a retired ID. Alter the table in place or preserve its original "
                            "sqlite_sequence high-water mark during the rebuild."))
            for key in sorted(set(definitions) | set(restored)):
                if definitions.get(key) != restored.get(key):
                    out["issues"].append(dict(path=file.relative_to(root).as_posix(), line=line,
                        stage="down", code="schema_drift",
                        message=f"Schema drift in {key[1]}. Restore its original definition."))
            if out["issues"]:
                out["status"] = "fail"
                out.update({k: out["issues"][0][k] for k in ("path", "line", "stage")})
            else:
                out.update(path=file.relative_to(root).as_posix(), line=line, stage="down")
        except (sql.Error, Problem, OSError, UnicodeError, OverflowError) as exc:
            message = str(exc) if isinstance(exc, Problem) else (
                f"{getattr(exc, 'sqlite_errorname', type(exc).__name__)} during {stage}. "
                "Check SQLite syntax, constraints, fixture coverage and restricted operations.")
            out.update(status="error", path=file.relative_to(root).as_posix(), line=line, stage=stage)
            out["issues"].append(dict(path=out["path"], line=line, stage=stage,
                                      code="incomplete", message=message))
    for issue in out["issues"]:
        issue["scenario"] = scenario
    return out


def rehearse(history, pair, root, *, budget=None, exports=None):
    """Keep one result per version, with the most severe outcome at the top."""
    plans = [] if budget is not None else None
    baseline = replay(history, pair, root, "baseline", plans=plans)
    runs = [baseline]
    if "during" in pair:
        runs.append(replay(history, pair, root, "workload"))
    if plans is None and len(runs) == 1:
        return baseline
    extras = {}
    if plans is not None:
        summary = dict(planned=len(plans), attempted=0, rejected=0, unchanged=0, tested=0)
        extras["probes"] = summary
        if any(run["status"] != "pass" for run in runs):
            summary["stop"] = "earlier finding"
        elif not plans:
            summary["stop"] = "no eligible table"
        else:
            for plan in plans:
                if (summary["attempted"] >= MAX_PROBES or budget["left"] <= 0
                        or time.monotonic() >= budget["deadline"]):
                    summary["stop"] = "budget"
                    break
                summary["attempted"] += 1
                budget["left"] -= 1
                run = replay(history, pair, root, "probe", probe=plan)
                if "skipped" in run:
                    summary["rejected" if run["skipped"] == "constraint" else "unchanged"] += 1
                    continue
                runs.append(run)
                summary["tested"] += 1
                if run["status"] != "pass":
                    summary["stop"] = "finding"
                    if exports is not None and run["status"] == "fail" and not exports:
                        exports.append(plan.command)
                    break
    decisive = max(runs, key=lambda run: EXIT[run["status"]])
    return {**decisive, "runs": runs, **extras}


def changes(base):
    if not base:
        return None
    if not re.fullmatch("[a-fA-F0-9]{7,64}", base):
        raise Problem("The base must be a Git commit ID.")
    try:
        data = subprocess.run(["git", "diff", "--no-renames", "--name-only", "-z",
                               base, "HEAD", "--"], capture_output=True, timeout=12, check=True)
        return {os.fsdecode(p) for p in data.stdout.split(b"\0") if p}
    except (OSError, subprocess.SubprocessError) as exc:
        raise Problem("Cannot read the Git base. Fetch the base commit or run locally with --all.") from exc


def identify(path, root):
    """Normalize paired files and numbered folders while retaining actual paths."""
    match = PATTERN.fullmatch(path.name)
    if match:
        version, role = match.groups()
        return path.parent, version, path.name.rsplit(".", 2)[0], role, "pair"
    folder, role = DIRECTORY.fullmatch(path.parent.name), ROLE.fullmatch(path.name)
    if path.parent != root and folder and role:
        return path.parent.parent, folder[1].replace("-", ""), path.parent.name, role[1], "folder"
    return None


def discover(root, changed, force):
    """Select changed versions and replay dependent versions in order."""
    groups = defaultdict(dict)

    def collect(path):
        info = identify(path, root)
        if info:
            folder, version, stem, role, layout = info
            groups[folder][path] = version, stem, role, layout

    for folder, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d not in IGNORE and not (Path(folder) / d).is_symlink())
        for filename in sorted(files):
            if filename.endswith(".sql"):
                collect(Path(folder) / filename)
    for rel in sorted(changed or ()):
        path = root / rel
        if not set(Path(rel).parts) & IGNORE and identify(path, root) and not path.exists():
            if not path.parent.resolve().is_relative_to(root):
                raise Problem("Changed migration path leaves the repository.")
            collect(path)

    for folder, files in groups.items():
        edits = [info for path, info in files.items()
                 if changed is None or path.relative_to(root).as_posix() in changed]
        if not edits:
            continue
        if not force and "sqlite" not in folder.relative_to(root).as_posix().lower():
            if not any(role == "up" and p.is_file() and DIALECT.search(read(p))
                       for p, (_, _, role, _) in files.items()):
                continue
        versions = defaultdict(dict)
        labels = defaultdict(set)
        for path, (number, stem, role, layout) in files.items():
            if not path.exists():
                raise Problem(f"{path.relative_to(root)} was removed. Keep published migration history intact.")
            if len(number) > 30:
                raise Problem("Migration version exceeds 30 digits.")
            version = int(number)
            pair = versions[version]
            if role in pair:
                raise Problem(f"Duplicate migration {number}.{role} in {folder.relative_to(root)}.")
            labels[version].add((stem, layout))
            pair[role] = path

        workloads = {int(n) for n, _, role, _ in edits if role == "during"}
        first = min((int(n) for n, _, role, _ in edits if role != "during"), default=float("inf"))
        history = []
        for version, pair in sorted(versions.items()):
            path = next(iter(pair.values()))
            targeted = version >= first or version in workloads
            if "up" not in pair or ((targeted or "during" in pair) and "down" not in pair):
                raise Problem(f"{path.relative_to(root)} needs matching up.sql and down.sql files.")
            if len(labels[version]) != 1:
                raise Problem(f"{path.relative_to(root)} has mismatched filenames for this version.")
            if targeted:
                yield history.copy(), pair
            history.append(pair["up"])


def check(root, changed=None, force=False, *, probe=False, exports=None):
    root = Path(root).resolve(strict=True)
    if not root.is_dir():
        raise Problem("Expected a project directory.")
    results = []
    budget = dict(left=MAX_PROBES_TOTAL, deadline=time.monotonic() + 30) if probe else None
    for history, pair in discover(root, changed, force):
        if len(results) >= 100:
            raise Problem("More than 100 targeted versions. Run against a narrower directory.")
        results.append(rehearse(history, pair, root, budget=budget, exports=exports))
    return results


def safe(value):
    return re.sub(r"[^A-Za-z0-9 _./()'+:,-]", "?", str(value))[:450].replace("::", ": ")


def label(run):
    if "probe" not in run:
        return run["scenario"]
    event = run["probe"]
    field = "." + event["column"] if event["column"] else ""
    suffix = f" ({event['edge']} key)" if event.get("edge") else ""
    return safe(f"probe {event['operation']} {event['table']}{field}{suffix}")


def coverage(result):
    p = result["probes"]
    stop = f", {p['stop']}" if "stop" in p else ""
    return (f"{safe(result['migration'])} - {p['tested']} tested, {p['rejected']} rejected, "
            f"{p['unchanged']} unchanged, {p['planned'] - p['attempted']} untried{stop}")


def display(results, ci):
    runs = [run for result in results for run in result.get("runs", (result,))]
    for result in runs:
        print(f"{result['status'].upper()}  {safe(result['path'])}:{result['line']}  "
              f"({label(result)}, {result.get('seed', 'incomplete')} rehearsal)")
        for table, counts in result["rows"].items():
            print(f"  {safe(table)}  {counts['before']} -> {counts['after']}  "
                  f"missing {counts['removed']}, unexpected {counts['added']}")
        for issue in result["issues"][:15]:
            msg = safe(f"{issue['scenario']}/{issue['stage']}: {issue['message']}")
            path = safe(issue["path"])
            print(f"  {path}:{issue['line']} [{issue['stage']}] {msg}")
            if ci:
                print(f"::error file={path.replace(',', '%2C').replace(':', '%3A')},line={issue['line']}::{msg}")
    summaries = [coverage(r) for r in results if "probes" in r]
    if not ci:
        for summary in summaries:
            print("Probes " + summary)
    if ci and results:
        print("::sandbox-summary::")
        print("### Rollback Witness\n\nMigration | Replay | Result | Missing | Unexpected\n---|---|---|---:|---:")
        for item in runs:
            rows = list(item["rows"].values())
            counts = [str(sum(r[k] for r in rows)) if item["status"] != "error" else "?"
                      for k in ("removed", "added")]
            print(f"`{safe(item['migration'])}` | {label(item)} | "
                  f"{item['status'].upper()} | {' | '.join(counts)}")
        for item in runs:
            for issue in item["issues"]:
                if issue.get("code") == "sequence_regression":
                    print(f"\n**ID reuse risk** in `{safe(issue['table'])}` at "
                          f"`{safe(issue['path'])}:{issue['line']}`. The row counts still match.")
                elif issue.get("code") in {"row_change", "missing", "unexpected"}:
                    print(f"\n**{item['scenario']}** at `{safe(issue['path'])}:{issue['line']}` "
                          f"{safe(issue['message'])}")
        for summary in summaries:
            print("\nProbes " + summary)
        print("\nOnly synthetic data and migration-defined rows were compared. No row values are logged.")
        print("::end-sandbox-summary::")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", nargs="?", default=".")
    parser.add_argument("--ci", action="store_true", help="Emit Chainguard annotations and summary.")
    parser.add_argument("--sqlite", action="store_true", help="Treat every matching directory as SQLite.")
    parser.add_argument("--json", action="store_true", help="Emit a machine-readable report.")
    parser.add_argument("--probe", action="store_true", help="Try bounded, generated application writes.")
    parser.add_argument("--save-probe", type=Path, metavar="NEW_FILE",
                        help="Save the first failing generated write. Implies --probe and never overwrites.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--all", action="store_true", help="Rehearse every discovered version.")
    mode.add_argument("--base", help="Git base commit ID for committed changes relative to HEAD.")
    args = parser.parse_args()
    try:
        base = None if args.all else args.base or os.environ.get("CHAINGUARD_BASE_REVISION")
        if base and Path(args.root).resolve() != Path.cwd().resolve():
            raise Problem("Use a Git base only from the repository root.")
        exports = [] if args.save_probe else None
        found = check(args.root, changes(base), args.sqlite,
                      probe=bool(args.probe or args.save_probe), exports=exports)
        if exports:
            try:
                with args.save_probe.open("x", encoding="utf-8", newline="\n") as stream:
                    stream.write(exports[0] + "\n")
            except OSError as exc:
                raise Problem("Could not save the probe. Choose an unused, writable filename.") from exc
        code = max((EXIT[r["status"]] for r in found), default=0)
        if args.json:
            print(json.dumps({"format": 1, "checked": len(found), "results": found}, ensure_ascii=True))
        else:
            display(found, args.ci)
        return code
    except (Problem, OSError, UnicodeError, ValueError) as exc:
        message = safe(exc) if isinstance(exc, Problem) else "Could not read the migration files."
        if args.json:
            print(json.dumps({"format": 1, "error": message}))
        else:
            print(("::error::" if args.ci else "ERROR ") + message)
        return 2


if __name__ == "__main__":
    sys.exit(main())
