# Phase 1.3: digest code in `parser/`

Plan item: [plan.md](plan.md), Phase 1, step 3.

The code that computes statement digests now lives in `parser/`. It no longer reads any server global. Digests are unchanged.

## Why a move, not a sink interface

The plan said to put digest computation "behind a sink interface so the library can produce digests without Performance Schema". The digest code turned out not to depend on Performance Schema:

- The lexer, the hint scanner and three grammar actions write tokens into a plain `sql_digest_state` through `digest_add_token()`, `digest_reduce_token()` and `digest_adjust_by_numeric_column_token()`.
- Performance Schema only receives the finished digest, in one `MYSQL_DIGEST_END` call at the end of `parse_sql()`. The grammar turns that call off for `PREPARE`, `EXECUTE` and `DEALLOCATE PREPARE`.
- `sql_digest.cc` needs the token numbers (`sql_yacc.h`, `parser/lex_token.h`), `Lexer_yystype`, `String`, SHA-256 and the charset code. Apart from `sql_yacc.h`, all of those are in `include/`, `mysys`, `strings` or `parser/`.
- Its one server dependency was the global `max_digest_length`, which backs the `max_digest_length` system variable.

A sink interface would have made the digest pluggable at the cost of a virtual call per token, without removing a dependency. The plan's goal has the library itself return a digest, so the code moved as it is.

## What moved

| From `sql/` | To `parser/` | What it is |
|---|---|---|
| `sql_digest.h` | [sql_digest.h](../parser/sql_digest.h) | `sql_digest_storage`, `compute_digest_hash()`, `compute_digest_text()` |
| `sql_digest_stream.h` | [sql_digest_stream.h](../parser/sql_digest_stream.h) | `sql_digest_state` and the functions the lexer and grammar call |
| `sql_digest.cc` | [sql_digest.cc](../parser/sql_digest.cc) | the digest computation |
| `lexer_yystype.h` | [lexer_yystype.h](../parser/lexer_yystype.h) | `Lexer_yystype`, the token value the lexer produces; the digest code reads identifiers from it |

The server still compiles `parser/sql_digest.cc` as part of `sql_main`. All includes outside `router/` were updated, including [include/pfs_statement_provider.h](../include/pfs_statement_provider.h), Performance Schema and its unit-test stub, and one `#include` line each in [sql/sql_yacc.yy](../sql/sql_yacc.yy) and [sql/sql_hints.yy](../sql/sql_hints.yy).

## `max_digest_length`

- **The variable** and `get_max_digest_length()` are now defined in [sql/mysqld.cc](../sql/mysqld.cc) and declared in [sql/mysqld.h](../sql/mysqld.h), next to the server's other system variables. Every caller already included `mysqld.h`.
- **The digest code** used the variable in three bounds checks in `compute_digest_text()`. Those checks now compare against `MAX_DIGEST_STORAGE_SIZE` (1 MB). This gives the same results:
  - `read_token()` and `read_identifier()` return either a position within the digest's bytes, or `MAX_DIGEST_STORAGE_SIZE + 1` when the input is exhausted.
  - A digest never holds more bytes than `max_digest_length`: the server's buffers are that size, and Performance Schema's copies are truncated copies of them.
  - `max_digest_length` is at most `MAX_DIGEST_STORAGE_SIZE`.

  So both the old and the new checks are true exactly when the input is exhausted.

## Forwarding files for Router

Router includes `sql/lexer_yystype.h` and `sql/sql_digest_stream.h`. As in [Phase 1.2](phase1.2.md), those paths are now one-line files that include the moved file: [sql/lexer_yystype.h](../sql/lexer_yystype.h), [sql/sql_digest_stream.h](../sql/sql_digest_stream.h). They go away with the Router switch.

## Testing

- `mysqld`, `parser_golden-t`, Router's `sql_lexer` and `routing` plugin, the `rewriter`, `rewrite_example` and `ddl_rewriter` plugins, and the Performance Schema unit tests `pfs-t` and `pfs_misc-t` build in a debug build, with no warnings.
- `pfs-t` (429 checks) and `pfs_misc-t` (3 checks) pass.
- Golden corpus ([Phase 0.2](plan0.2.md)): all 438,047 statements give the same results, including the digest text and hash, with the default `sql_mode` and with the lexer modes. `compare` ignored the 2 stack-overrun messages, as before.
- MTR: the 37 tests from Phase 1.2 (`main.parser*`, `main.keywords`, `main.information_schema_keywords`, `main.func_digest*`, `perfschema.*digest*`) and the whole `query_rewrite_plugins` suite (38 tests) pass.
