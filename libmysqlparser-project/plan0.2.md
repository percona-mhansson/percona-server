# Phase 0.2: the golden corpus

Plan item: [plan.md](plan.md), Phase 0, step 2.

The golden corpus is a set of about 438,000 SQL statements. For each one it records what the server's parser does with it. Every later phase must reproduce these records exactly, and one command compares a new recording with the baseline.

## What was built

- **Driver script:** [scripts/parser_golden_corpus.py](scripts/parser_golden_corpus.py) has five subcommands:
  - `extract` collects statements from `mysql-test`. It reads `.test` and `.inc` files the way `mysqltest` does, handling delimiters, `--error`, here-documents and `if`/`while` blocks. It also reads the statements echoed in `.result` files, because those include `eval` statements with their variables filled in.
  - `fuzz` makes mutated copies of corpus statements: truncations, deleted, duplicated or swapped tokens, and injected comments, quotes and keywords. The seed is fixed, so the same input always gives the same output.
  - `record` feeds a corpus to the recorder binary in parallel batches. If a statement crashes the recorder, it is recorded as `crash` and the run carries on with the next statement.
  - `compare` diffs two recordings field by field. This is the check every later phase has to pass.
  - `stats` summarizes a corpus or a recording.
- **Recorder:** [unittest/gunit/parser_golden-t.cc](../unittest/gunit/parser_golden-t.cc), a gunit test that is skipped unless `PARSER_GOLDEN` is set. For each statement it:
  - runs the lexer on its own over the whole statement and records every token: its name and its byte offsets. Keywords are recorded by spelling (taken from `symbols[]` in `lex.h`) instead of token number, because Phase 1 may renumber tokens.
  - parses the statement with `parse_sql()`, the function the server uses, and records the digest text, the digest hash, the error code, SQLSTATE and message (the message includes the position), and any warnings or notes.

  Each statement gets a fresh `LEX` and `MEM_ROOT`, so one statement can't affect the next. Nothing is executed.
- **Build:** [unittest/gunit/CMakeLists.txt](../unittest/gunit/CMakeLists.txt) adds `parser_golden` to `SERVER_TESTS`. Build it with `ninja parser_golden-t`.

## The recorded corpus

The data lives in [golden-corpus/](golden-corpus/), which [.gitignore](.gitignore) keeps out of git. It includes a `SHA256SUMS` file:

| File | Size | Contents |
|---|---|---|
| `mtr.jsonl` | 95 MB | 338,047 unique statements: 247k from 13.7k `.test`/`.inc` files, and 91k found only in `.result` files |
| `fuzz.jsonl` | 24 MB | 100,000 fuzzed statements (seed 20261217) |
| `golden-default.jsonl` | 420 MB | records for both corpus files, with the server's default `sql_mode` |
| `golden-lexmodes.jsonl` | 415 MB | the same, with `DEFAULT` plus the modes the lexer reacts to: `ANSI_QUOTES`, `PIPES_AS_CONCAT`, `NO_BACKSLASH_ESCAPES`, `IGNORE_SPACE`, `HIGH_NOT_PRECEDENCE` |

Results with the default `sql_mode`:

| Outcome | Statements |
|---|---|
| parsed without error | 302,358 |
| failed with an error | 135,668 (96,925 of them `ER_PARSE_ERROR`, mostly fuzzed statements) |
| crashed the recorder | 21 |
| raised warnings | 18,371 |

A full recording takes about 30 seconds on 14 cores. Recording again with other batch sizes and job counts gives identical output.

To record and compare (run from the source root):

```sh
P=libmysqlparser-project/scripts/parser_golden_corpus.py
B=build/debug/runtime_output_directory/parser_golden-t
G=libmysqlparser-project/golden-corpus
$P record --binary $B $G/mtr.jsonl $G/fuzz.jsonl -o new-default.jsonl
$P compare $G/golden-default.jsonl new-default.jsonl \
    --corpus $G/mtr.jsonl --corpus $G/fuzz.jsonl
```

Add `--sql-mode DEFAULT,ANSI_QUOTES,PIPES_AS_CONCAT,NO_BACKSLASH_ESCAPES,IGNORE_SPACE,HIGH_NOT_PRECEDENCE` to compare against `golden-lexmodes.jsonl`.

## Which source the baseline reflects

**The recorded files include the Phase 1.1 changes.** [Phase 1.1](phase1.1.md) (`Lexer_context`) was being written in this worktree at the same time, and its source files were already in place when the recorder was last built. So the recordings correspond to commit `49e0214c593`, not to its parent `fb2d585b2d9`.

So the files work as a baseline for Phase 1.2 onwards, but they don't yet show that Phase 1.1 left behavior unchanged. To show that, record the corpus from a build of `fb2d585b2d9` (with `parser_golden-t.cc` and the CMake change added) and compare it with these files.

## Differences from a real server

The recorder runs the parser in the gunit environment, not in `mysqld`. Some results are artifacts of that environment. They are stable from run to run, but a running server would behave differently:

- **No storage engines:** no engine plugins are loaded. Any statement naming an engine (`ENGINE=InnoDB`, ...) fails with `ER_UNKNOWN_STORAGE_ENGINE` (1286); that's 18,045 statements. Without `NO_ENGINE_SUBSTITUTION`, which is part of the default `sql_mode`, those statements crash the recorder instead. This is why the lexer-mode recording keeps `DEFAULT` in its mode list.
- **The 21 crashes:** they are all `EXPLAIN ... FOR SCHEMA`. Changing the current database needs locking that the unit-test setup doesn't initialize.
- **Fixed session state:** the current database is `test`, `lower_case_table_names` is 0, and the character set is the server default. Statements written for other character sets, such as the sjis tests, are parsed as utf8mb4.

The recorder also does some setup that `mysqld` does at startup and the unit-test setup doesn't:

- It calls `init_sql_command_flags()`, which `make_cmd()` needs.
- It initializes the component registry, which `~sp_head()` uses.
- It pins `lower_case_table_names`. The server detects this setting from the data directory, and parallel recorders raced on that detection, so results varied from run to run.

## Differences from the plan's wording

- **Token stream:** the tokens come from a separate run of the lexer, not from the parser's own calls to it. That gives the whole token stream even for statements that fail to parse. Byte offsets are the lexer's raw positions; with `IGNORE_SPACE`, a token's end includes the whitespace the lexer skipped after it.
- **Error position:** recorded as part of the error message ("near '...' at line N"), not as a separate field.
- **Fuzz corpus:** made by mutating corpus statements, not by a coverage-guided fuzzer. The OSS-Fuzz style fuzzer is Phase 4, step 4.

## Open questions

- **Where to keep the data:** about 840 MB uncompressed, or about 32 MB per recording with xz. It's too big for git as it is, and the corpus and recordings must stay together because they belong to one version of `mysql-test`. Options: a CI artifact, a separate repository, or compressed files in the tree.
- **CI:** nothing runs the comparison automatically yet.

## Testing

- `parser_golden-t` builds in a debug build. Without `PARSER_GOLDEN` it reports the test as skipped.
- Two full recordings with different batch sizes and job counts were identical, for both `sql_mode` settings.
- `merge_large_tests-t`, which now includes the test too, was not built.
- `clang-format` was not available, so the code was formatted by hand.
