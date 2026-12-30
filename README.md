# Rollback Witness

**Will a database rollback restore your data?** Rollback Witness runs SQLite upgrades and rollbacks on synthetic records inside a Chainguard Check. It generates application writes, compares rows, schema and ID allocation history, then points to the SQL that needs attention.

**See a live Check** · [Ticket rollback PR](https://github.com/AUMANSH/rollback-witness/pull/5) · [Chainguard failure on line 7](https://github.com/AUMANSH/rollback-witness/pull/5/checks?check_run_id=163060960210) · [Chainguard pass after the fix](https://github.com/AUMANSH/rollback-witness/pull/5/checks?check_run_id=163061491259)

## Find a lost reservation between two passing warehouses

An inventory audit snapshots one batch across three sites. The first and last warehouses keep every new reservation after rollback. The middle site silently goes from eight reserved units back to seven. All three rows survive and SQLite still reports a healthy database.

```sh
python -B report.py --middle-demo --output .witness/middle.html
python -I -B checks/witness.py examples/sqlite-lots --all --probe --ci
python -B -m unittest -v test_middle
```

Open `.witness/middle.html` and select **Compare repaired rollback**. The demo plants a stale restore in a temporary copy. See the baseline and both boundary updates pass before the middle update fails at line 2. The [committed rollback](examples/sqlite-lots/002_audit.down.sql) removes only the audit fields. All six generated writes pass after the repair. The [independent test](test_middle.py) executes the exported statement in fresh SQLite databases and verifies the counts at all three sites.

## Find a lost reservation across two warehouses

Two warehouses stock the same product. A customer reserves one unit at the second site while a new release is live. Restoring the old count at that site erases the reservation. Both records survive, every key remains valid and SQLite reports a healthy database.

Run the [warehouse example](examples/sqlite-reservations) from this repository with Python 3.11+ and SQLite 3.35+.

```sh
python -B report.py --warehouse-demo --output .witness/warehouses.html
python -I -B checks/witness.py examples/sqlite-reservations --all --probe --ci
```

Open `.witness/warehouses.html` and choose **Compare repaired rollback**. The demo adds the stale restore to a temporary copy, runs the checker, then reruns it against the committed repair. The second command checks only the repaired migrations.

| Synthetic reservation count | Before rollback | Stale restore | In-place repair |
| --- | ---: | ---: | ---: |
| First warehouse | 2 | 2 | 2 |
| Second warehouse | 8 | 7 | 8 |
| Rows in stock | 2 | 2 | 2 |

The checker targets the complete `(warehouse, sku)` key. In the failing replay, the first key passes and the last key fails on line 2. The [independent tests](test_composite.py) execute the exported statement in a fresh SQLite connection and verify that it changes exactly one row.

## Find an overwritten edit

A ticketing release takes a copy of every ticket label. A support agent edits one label after deployment. The rollback restores the old labels. Both tickets survive, but the agent's edit disappears.

Run the comparison in this repository with Python 3.11+ and SQLite 3.35+.

```sh
python -B report.py --demo --output .witness/tickets.html
```

Open `.witness/tickets.html` in a browser and select **Compare repaired rollback**. The demo runs the [ticket migration](examples/sqlite-tickets/003_priority) against two temporary copies. It deliberately adds a stale update to one rollback. The regular baseline passes. The generated edit fails on line 2, then the same edit passes after the repair. The report works offline, with filters for failures, table names and operations. You can print the selected replay. No row values are included.

| Run | Tickets before | Tickets after | Missing expected records | Unexpected records |
| --- | ---: | ---: | ---: | ---: |
| Stale rollback without a write | 2 | 2 | 0 | 0 |
| Stale rollback after a generated label edit | 2 | 2 | 1 | 1 |
| Repaired rollback after the same edit | 2 | 2 | 0 | 0 |

### Try it on another SQLite project

```sh
python -I -B checks/witness.py path/to/project --all --probe --ci
python -I -B checks/witness.py path/to/project --all --save-probe repro.sql
python -B report.py path/to/project --output .witness/project.html
```

- **Migration layouts.** Use paired files such as `002_note.up.sql` and `002_note.down.sql`, or [numbered folders](https://docs.diesel.rs/2.2.x/diesel_migrations/struct.FileBasedMigrations.html) such as `003_priority/up.sql` and `003_priority/down.sql`. Optional `witness.sql` and `during.sql` files go in the same numbered folder. Both layouts can share one history. Each number must be unique. Timestamp names such as `2026-12-28-160500_center` sort by their digits. Only SQL files are read. Framework-specific metadata and transaction wrappers are outside this check.
- **Generated writes.** The [hosted configuration](.chainguard/ci.yaml) enables `--probe`. A plain local run without the flag retains the baseline and any explicit workload. It tries numeric and text edits and deletes on primary-key tables. Inserts use a single generated integer key. Each candidate runs in its own in-memory database. No application credentials or production records are needed.
- **Reproduction.** `--save-probe` enables probes and saves the first failing generated statement in a new file. It contains identifiers and fixed expressions. Run against one migration directory to narrow the search. To replay the finding without probes, copy that statement into a new matching `.during.sql` or `during.sql` file, then run the plain checker. Keep any existing workload intact. If no generated write produces a data or schema failure, no file is created.
- **Composite keys.** For a multi-column primary key, the checker orders complete keys by declared key position using binary comparisons. It samples the first, last and middle keys in that order within the probe budget, including on WITHOUT ROWID tables. For four or more keys with an even count it chooses the upper middle. It skips partial keys containing NULL, never repeats a rank for one operation on one column, and omits inserts on composite keys.
- **Coverage.** The checker attempts at most nine generated writes per version and 48 per command. For three sampled ranks, it tries different columns at each rank before moving to the next. On a single table with two editable columns, this gives six independent edits and three deletes. Multiple tables share the budget in round-robin order. It starts no more probes after 30 seconds or a finding in that version. Constraints, unchanged state and untried candidates are counted separately. No eligible table means the baseline ran without generated write coverage. Add an explicit workload for unsampled keys, new key combinations, business rules and multi-step writes.
- **Reports.** Run [report.py](report.py) from this repository. The two-file installation keeps the CI checker standalone. The HTML report includes schema identifiers and relative paths. It omits fixture values. Choose a new output path for each report. A real scan returns the same exit status as the checker. Demo mode succeeds only when it verifies both the planted failure and the repair.

## Team and contributions

| Contributor | Example | Verified result |
| --- | --- | --- |
| [Komal Kumari](https://github.com/komalkumari88-kk) | [Refund ownership regression](https://github.com/AUMANSH/rollback-witness/pull/3) | Catches refunds assigned to the wrong orders even when totals and foreign keys still match. |
| [Aumansh Gupta](https://github.com/AUMANSH) | [SQLite ID allocation check](https://github.com/AUMANSH/rollback-witness/pull/4) | Catches reuse of a retired ticket ID even when all surviving rows match. |

Both cases run in the [Windows and Linux test suite](https://github.com/AUMANSH/rollback-witness/actions/runs/52689291638). The linked pull requests show the changes, reviews and test results. See the [post-deployment refund comparison](https://github.com/AUMANSH/rollback-witness/pull/6) and the [generated ticket edit](https://github.com/AUMANSH/rollback-witness/pull/7) for the subsequent work.

## Why test the data?

A store adds a note to each order. To reverse the change, a migration copies the orders into a new table, drops the original and renames the copy. Every order survives. SQLite's [foreign-key actions](https://www.sqlite.org/foreignkeys.html#fk_schemacommands) remove all linked refunds when the original table is dropped. Integrity checks still pass.

| Synthetic ledger | Before | Rebuild parent | Drop only the added column |
| --- | ---: | ---: | ---: |
| Orders | 1 | 1 | 1 |
| Refunds | 3 | 0 | 3 |
| Refunded amount in paise | 5,200 | 0 | 5,200 |
| Foreign key violations | 0 | 0 | 0 |
| Witness result | Baseline | Fail | Pass |

### What if every row survives?

SQLite can still issue the wrong ID. Suppose tickets 1 and 2 have been issued and ticket 2 is retired. Rebuilding the table by copying only ticket 1 can erase the [AUTOINCREMENT history](https://www.sqlite.org/autoinc.html). A new ticket can now reuse ID 2 and inherit a reference meant for the old ticket.

The [regression test](test_sequences.py) performs a real insert in each independent in-memory database. The checker reads the counter and does not need to make that extra insert.

| Ticket ledger | Before migration | Copy surviving tickets | Drop only the new column |
| --- | ---: | ---: | ---: |
| Existing tickets | 1 | 1 | 1 |
| Integrity | OK | OK | OK |
| ID allocated to the next ticket | 3 | 2 | 3 |
| Witness result | Baseline | Fail on the table drop | Pass |

To exercise this protection in your own project, create two synthetic records in a `.witness.sql` fixture and delete the record with the largest generated ID before the upgrade. Run `python -B -m unittest -v test_sequences` in this repository to reproduce the example.

### What about a refund issued after deployment?

Suppose a release saves the original three refunds, then adds a reason field. A customer receives ₹125 while the new version is live. Restoring the saved copy on rollback erases that fourth refund. All original records survive and every foreign key still resolves.

Add an optional [`002_reason.during.sql`](examples/sqlite-refunds/002_reason.during.sql) next to the migration pair. The baseline and workload run in separate in-memory databases. Generated probes can add more replays.

| Replay | Expected state before rollback | Restore the old copy | Drop only the new field |
| --- | --- | --- | --- |
| Baseline | 3 refunds | 3 survive, pass | 3 survive, pass |
| With application writes | 4 refunds | 3 survive, fail | 4 survive, pass |

Try the [repaired example](examples/sqlite-refunds) and the [regression suite](test_workloads.py) from the repository root.

```sh
python -I -B checks/witness.py examples/sqlite-refunds --all --ci
python -B -m unittest -v test_workloads
python -B benchmark_workloads.py
```

To reproduce the failure in a disposable copy, replace `002_reason.down.sql` in that example with the SQL below. Run the first command again. The workload replay reports a missing refund at the delete on line 2. The baseline passes.

```sql
-- Deliberate fault for the synthetic example
DELETE FROM refunds;
INSERT INTO refunds(id, order_id, amount_paise)
SELECT id, order_id, amount_paise FROM refunds_before;
ALTER TABLE refunds DROP COLUMN reason;
DROP TABLE refunds_before;
```

The tests also cover a changed amount, a deletion and an order reassignment that preserves the total. The benchmark alternates 31 runs per configuration, checks every result against a warm-up and reports median and p95 times. It measures local discovery and replay for one migration, excluding interpreter startup, Git and hosted queue time.

## Try it

From the repository root, use Python 3.11+ with SQLite 3.35+ and Git. No pip install, database credentials or network connection are needed.

```sh
python -I -B checks/witness.py --all
python -B -m unittest -v
python -I -B checks/witness.py --all --json
```

The committed migration is safe. The regression test copies it into a temporary directory, plants the parent-table rebuild, checks the exact failure and repairs the SQL. To see the failure on a branch, replace `migrations/002_note.down.sql` with the following intentionally faulty SQL. Use this only on the synthetic example.

```sql
-- Rebuilding the parent silently deletes its children.
CREATE TABLE replacement (
    id INTEGER PRIMARY KEY,
    amount_paise INTEGER NOT NULL CHECK (amount_paise > 0)
);
INSERT INTO replacement SELECT id, amount_paise FROM orders;
DROP TABLE orders;
ALTER TABLE replacement RENAME TO orders;
```

Run the first command again. The report should identify line 7 and three missing refunds. Restore the original migration and rerun. The same Check should pass.

```sql
ALTER TABLE orders DROP COLUMN note;
```

## Install in another project

From a local clone of this repository, run these commands with Python 3.11 or later. Replace `../your-repo` with an existing repository directory.

```sh
python -I -B setup_checks.py install ../your-repo
python -I -B setup_checks.py validate ../your-repo
```

Installation is offline. It copies only the configuration and the checker, skips identical files and stops on a conflict. In the target repository run `python -I -B checks/witness.py --all --json` and confirm that `checked` is greater than zero for a project with applicable migrations. If you have customized CI, use the manual instructions below.

Validation uses an installed `chainctl` or downloads a temporary CLI from `dl.enforce.dev` and checks its SHA-256 digest against the release manifest from the same site. It does not log in. To enable the hosted service for an existing organization, run `python -I -B setup_checks.py activate YOUR_ORG` from this clone in an interactive terminal. That runs the official [Starter enrollment](https://www.chainguard.dev/docs/get-started/checks-and-workspaces) after validation. Review the terms for Checks and Workspaces in the prompts. Restrict the GitHub App to the intended repository. The separate Chainguard Develop connection is optional for Checks.

### Manual setup and migration conventions

1. Enable [Chainguard Checks](https://www.chainguard.dev/docs/chainguard/checks/getting-started) for your GitHub repository. Run `chainctl develop init` for your organization and grant the Chainguard App access to the target repository. Copy [ci.yaml](.chainguard/ci.yaml) and [witness.py](checks/witness.py) into the same paths in the target repository. The .chainguard directory is reserved for environment definitions and lockfiles. If you already have a configuration, merge the rollback-witness entry and its two packages into that configuration. Keep the script path intact.
2. Use paired UTF-8 SQL files such as `001_users.up.sql` and `001_users.down.sql`. The numeric prefix controls order. Each directory is an independent migration history. Add `-- dialect: sqlite` to the first up file for explicit detection. A folder name containing sqlite, or SQLite indicators such as PRAGMA foreign_keys, AUTOINCREMENT or WITHOUT ROWID in an up file, also activate detection. Use `--sqlite` to force detection in a SQLite-only repository.
3. The checker tries two rows per table with foreign keys filled in dependency order. For complex constraints, data-dependent cases or cycles, add `002_change.witness.sql` alongside the matching version. The fixture runs after the previous up files and before the new up file. Populate every existing user table with synthetic data. See the [refund fixture](migrations/002_note.witness.sql). Keep real user data out of fixtures.
4. Optionally add `002_change.during.sql` to exercise writes between upgrade and rollback. Use synthetic INSERT, UPDATE or DELETE statements without result sets. Complete any transactions in the same file. Schema changes, configuration statements and attached databases are rejected. With probes off, a version without a workload runs once.
5. Run `chainctl checks validate .` with the [Chainguard CLI](https://www.chainguard.dev/docs/chainguard/checks/chainctl-checks-reference), then open a pull request. The Check uses the Git base supplied by Chainguard, emits file annotations and a summary, and requests no network egress. The check environment installs Git and Python 3.13. No external services are required.

### Independent CI verification

The [GitHub Actions workflow](.github/workflows/rollback.yml) runs the tests, including [probe and report regressions](test_explorer.py), then runs the same generated probes as Chainguard. It also verifies the CLI download checksum and runs `chainctl checks validate .` without an account. A passing validation confirms the configuration format. To confirm hosted execution, open the Chainguard Checks (presubmit) result on a pull request and look for the rollback-witness job.

### Rehearsal evidence

In [PR #8](https://github.com/AUMANSH/rollback-witness/pull/8), the first warehouse passed while the [last warehouse lost a reservation](https://github.com/AUMANSH/rollback-witness/pull/8/checks?check_run_id=163215706990). After removing the stale restore, [both edits and both deletes passed](https://github.com/AUMANSH/rollback-witness/pull/8/checks?check_run_id=163216012867). The three-site demo above exercises the next case, where a boundary-only check misses the loss.

In [PR #5](https://github.com/AUMANSH/rollback-witness/pull/5), we deliberately planted a table rebuild in a synthetic rollback. The hosted Check flagged the drop while reporting zero missing and zero unexpected rows. Changing only the rollback to remove the added column in place preserved the ticket history. The checker and fixture stayed the same. Try the [repaired example](examples/sqlite-tickets) with `python -I -B checks/witness.py examples/sqlite-tickets --all --ci`.

The pre-event [refund rollback pull request](https://github.com/AUMANSH/rollback-witness/pull/1) has a [failing run](https://github.com/AUMANSH/rollback-witness/actions/runs/52650909560) and a [passing run](https://github.com/AUMANSH/rollback-witness/actions/runs/52651009993) in GitHub Actions. The first points to the table drop on line 7. The second retains all three refunds. These are development runs. An event-week Chainguard run is still needed.

The refund ownership test checks two refunds totaling 2,950 paise both before and after rollback. The faulty SQL swaps the two parent IDs. Both foreign keys still resolve. The checker detects both missing original rows and both unexpected replacements. Run just this case with `python -B -m unittest -v test_witness.WitnessTests.test_refund_order_swap_with_unchanged_totals`.

## What gets checked

- **Scope.** On a PR, Git identifies the earliest changed migration or fixture per directory. Every affected version from there forward is rehearsed separately. A workload-only edit targets just its own version. Earlier up files rebuild the baseline. Without a base, all detected versions run. Use `--base <commit-id>` from the root to compare committed changes with HEAD.
- **Workloads.** The second replay captures existing columns and retired ID counters after application writes. Its rollback must restore the original schema with that updated state. JSON counts migration versions once in `checked`. With workloads or probes, `runs` contains the individual results. The `probes` object reports attempted, rejected, unchanged and tested writes. The top-level result for the version reports the most severe outcome, with errors first and the baseline winning ties.
- **Data.** Row order is irrelevant. The comparison preserves duplicate counts, nulls, blobs, and SQLite value types. Missing and unexpected rows are counted separately. Values are omitted from reports.
- **Structure.** Columns, foreign keys, indexes, table definitions, views and triggers are compared. Each script must pass integrity and foreign-key checks. Each rehearsal runs in a new in-memory database.
- **Retired IDs.** For AUTOINCREMENT tables whose rows and columns return intact, the checker flags a counter that falls below its previous value when that value exceeded the largest surviving key. Restoring the counter or advancing it passes. Ordinary INTEGER PRIMARY KEY tables have no equivalent history to check.
- **Diagnosis.** The line for data loss is the first statement after which the original column values never return. A temporary table rebuild can therefore point at an earlier statement than the final cause. Schema differences use the final rollback statement. Check the reported SQL before applying a fix.

| Exit | Meaning |
| --- | --- |
| 0 | Rehearsals passed, or there were no applicable changes. An irrelevant PR exits quietly. JSON reports the number checked. |
| 1 | Observed changes to data or schema after rollback. |
| 2 | Incomplete coverage, malformed SQL, invalid history or another execution problem. Fix this before trusting a result. |

## Boundaries

Each rehearsal covers a bounded sample. The first migration starts with an empty schema. Workloads model a sequence of writes, without concurrent connections. Only data in the original tables and columns is expected to survive. If an upgrade removes or renames them, transforms their sampled values or leaves temporary tables or views, the workload reports incomplete coverage. It cannot infer how to translate writes between storage formats. Intentional loss also triggers findings. SQL definition differences can include equivalent rewrites. Use explicit fixtures for real domain constraints.

Use SQL that runs on SQLite with foreign keys enabled. The engine rejects attached databases, virtual-table creation, extension loading, disabling foreign keys and most configuration pragmas. SQL size is capped at 512 kB per file, with 10,000 rows per snapshot, 600 statements per rehearsal, 100 targets per run and a 12-second SQLite progress budget per replay. The job timeout is three minutes. Use an isolated runner for untrusted changes. A pull request can change the checker itself, so review changes to the CI directory.

## Development and attribution

Rollback Witness is an early build for Checkmate, Track 1, Build Your Own Check. The refund loss is a deliberately planted example. The test suite includes an independent temporary Git repository and verifies unrelated, failing and repaired commits. An official best-save pull request must be made during the event. The Check uses the [Chainguard configuration reference](https://www.chainguard.dev/docs/chainguard/checks/configuration) and [paired migration naming](https://github.com/golang-migrate/migrate/blob/master/MIGRATIONS.md).

[MIT license](LICENSE)
