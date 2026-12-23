# Phase 0.3: a gate on grammar conflicts

Plan item: [plan.md](plan.md), Phase 0, step 3.

The parser grammars now come with a list of their LALR conflicts, and a check fails if the conflicts change. Phase 2 rewrites the actions of hundreds of rules; this check makes sure that doesn't change how the grammar resolves ambiguities.

## Why `%expect` isn't enough

[sql/sql_yacc.yy](../sql/sql_yacc.yy) already declares `%expect 37`, and Bison fails if the number of shift/reduce conflicts differs, or if any reduce/reduce conflict appears. That leaves two kinds of change unnoticed:

- **Swaps:** a change that removes one conflict and adds another keeps the count at 37.
- **Precedence:** 297 conflicts are resolved by `%left`, `%right`, `%nonassoc` and `%prec`. Bison doesn't report or count them at all. Reordering two precedence lines changes how expressions parse and passes silently.

Both were tried on a copy of the grammar: Bison exits with 0 and the new check fails.

## What was built

- **Script:** [scripts/grammar_conflicts.py](scripts/grammar_conflicts.py), standard library only, three subcommands:
  - `check` runs Bison on the grammars, compares their conflicts with the baselines, and prints what was added and removed. It exits with 1 on any difference. With `--explain`, it also prints Bison's counterexamples for the new conflicts.
  - `update` rewrites the baselines.
  - `show` prints the conflicts of any grammar file.
- **Baselines:** [grammar-conflicts/](grammar-conflicts/) has one file per grammar. They are checked into git, so a change to them shows up in review:

  | File | Shift/reduce | Reduce/reduce | Resolved by precedence |
  |---|---|---|---|
  | `sql_yacc.yy.conflicts` | 37 | 0 | 297 |
  | `sql_hints.yy.conflicts` | 0 | 0 | 0 |

- **CTest:** [sql/CMakeLists.txt](../sql/CMakeLists.txt) registers a test named `grammar_conflicts`. It's added only when the build runs Bison itself (not with `USE_BISON_RESULTS_FROM_MAKE_DIST`) and CMake finds a Python 3 interpreter. It takes about 2 seconds.

To run the check (from the source root):

```sh
libmysqlparser-project/scripts/grammar_conflicts.py check
```

or `ctest -R grammar_conflicts` in a build directory.

## How a conflict is identified

Each entry in a baseline is one conflict in one parser state, for example:

```
S/R on QUICK: shift, not reduce kill_option: %empty
    in kill: KILL_SYM . kill_option expr
```

That is: the kind (`S/R`, `R/R` or `prec`), the lookahead token, the action Bison chose and the one it dropped (or, for `prec`, how precedence resolved it), and then the state's kernel items.

The entry contains no state numbers or rule numbers, because those change with every edit to the grammar. Mid-rule action symbols (`$@35`) are written without their numbers for the same reason. So editing an action, or adding a rule somewhere else, leaves the baselines unchanged. This was tested by adding an unused rule: the check still passes.

## When the check fails

If the change to the conflicts is intended:

1. Run `grammar_conflicts.py update`.
2. If the number of shift/reduce conflicts changed, also change `%expect` in the grammar.
3. Commit the new baseline with the grammar change, so that reviewers see the conflict diff.

`check --explain` shows why a new conflict exists. It runs Bison with `-Wcounterexamples` and prints the example inputs that the conflicting actions would parse differently. This needs Bison 3.7 or later and takes over two minutes on `sql_yacc.yy`, which is why the default check doesn't do it.

## Differences from the plan's wording

- **Counterexamples are not the gate.** The plan says to use `bison -Wcounterexamples`. That takes over two minutes on `sql_yacc.yy`, too slow for a check that runs on every build. The gate reads Bison's ordinary state report instead (about 1 second) and uses counterexamples only to explain a failure.
- **More than a count.** The plan names a conflict count, but `%expect` already enforces that. The gate compares the conflicts themselves, including those resolved by precedence.

## Limits

- **Bison versions:** the report format was checked with Bison 3.8.2. The script handles the differences known from older versions (`.` instead of `•` for the item dot, `%empty` instead of `ε`), but it hasn't been run with 3.0.4, the oldest version the build accepts.
- **CI:** the CTest entry was checked in a separate small CMake project that uses the same lines, not by reconfiguring the server build. `mysql-test-run.pl` runs the CTest tests when given `--unit-tests`, and by default when no suites or test names are given. So CI jobs that run unit tests through MTR should pick the check up. That hasn't been confirmed on a CI run yet.
