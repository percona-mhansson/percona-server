# Phase 1.2: keyword tables and generators in `parser/`

Plan item: [plan.md](plan.md), Phase 1, step 2.

The keyword tables and the three build-time generators now live in `parser/`, and the generated headers are written to the build's `parser/` directory. The generated headers are identical to before, except for the "See file" comment that names the generator.

## What moved

| From `sql/` | To `parser/` | What it is |
|---|---|---|
| `lex.h` | [lex.h](../parser/lex.h) | `symbols[]`: every keyword, function name and hint keyword, with its token |
| `lex_symbol.h` | [lex_symbol.h](../parser/lex_symbol.h) | `SYMBOL`, `LEX_SYMBOL` and the symbol groups |
| `sql_lex_hash.h`, `sql_lex_hash.cc` | [sql_lex_hash.h](../parser/sql_lex_hash.h), [sql_lex_hash.cc](../parser/sql_lex_hash.cc) | `Lex_hash`, the keyword lookup |
| `gen_lex_hash.cc` | [gen_lex_hash.cc](../parser/gen_lex_hash.cc) | writes `lex_hash.h`, the hash tables for `Lex_hash` |
| `gen_lex_token.cc` | [gen_lex_token.cc](../parser/gen_lex_token.cc) | writes `lex_token.h`, the token texts used by digests |
| `gen_keyword_list.cc` | [gen_keyword_list.cc](../parser/gen_keyword_list.cc) | writes `keyword_list.h`, for `INFORMATION_SCHEMA.KEYWORDS` |

The files are moved unchanged, except for their `#include` paths and the comments that name their own path.

## Build changes

- **[parser/CMakeLists.txt](../parser/CMakeLists.txt)** (new) builds and runs the generators. The top-level [CMakeLists.txt](../CMakeLists.txt) adds it just before `sql/`.
- **Targets:** `GenDigestServerSource` (`lex_token.h`) and `GenKeywordList` (`keyword_list.h`) moved to `parser/` with their names unchanged, because other directories depend on them by name. `lex_hash.h` was part of `GenServerSource` and now has its own target, `GenLexHash`. `GenServerSource` depends on it, so targets that depend on `GenServerSource`, such as Router's lexer, still get `lex_hash.h` first.
- **[sql/CMakeLists.txt](../sql/CMakeLists.txt)** compiles `parser/sql_lex_hash.cc` as part of the server, as before. The generated headers are no longer listed as sources of the server's targets. The server targets already depend on the generator targets, which orders the build.
- **Includes:** server code now includes `parser/lex.h`, `parser/lex_symbol.h`, `parser/sql_lex_hash.h`, `parser/lex_token.h` and `parser/keyword_list.h`. That includes two `#include` lines in [sql/sql_yacc.yy](../sql/sql_yacc.yy).
- **[unittest/gunit/xplugin/xpl/mysql_function_names.cmake](../unittest/gunit/xplugin/xpl/mysql_function_names.cmake)** reads the function names out of `lex.h` with a regular expression, so it now reads `parser/lex.h`.

## Forwarding files for Router

Router includes `sql/lex.h` and `sql/sql_lex_hash.h`, and compiles `sql/sql_lex_hash.cc` by path. To leave `router/` unchanged, those three paths are now one-line files that include the moved file: [sql/lex.h](../sql/lex.h), [sql/sql_lex_hash.h](../sql/sql_lex_hash.h), [sql/sql_lex_hash.cc](../sql/sql_lex_hash.cc). Only Router uses them. They go away with the Router switch, which is listed under future work in the plan.

## Differences from the plan's wording

- **Token numbers:** the plan wanted the token IDs generated from a single keyword source file, so that the generators no longer need Bison's `sql_yacc.h`. This was dropped. The token numbers are already explicit and frozen in the grammar's `%token` declarations, because digests depend on them. A second source would have to be kept in step with the grammar, and generating the grammar's 840 `%token` lines from it would conflict with every upstream release that adds a token. The generators still need Bison to have run first, which only matters for building the lexer without the grammar.

## Testing

- `mysqld`, `parser_golden-t`, Router's `sql_lexer` library and the `routing` plugin build in a debug build, with no warnings.
- The three generated headers are identical to the ones generated before the move, apart from the "See file" comment.
- Golden corpus ([Phase 0.2](plan0.2.md)): all 438,047 statements give the same results as the baseline, with the default `sql_mode` and with the lexer modes. As for Phase 1.1, `compare` ignored the 2 stack-overrun messages.
- 37 MTR tests pass: `main.parser*`, `main.keywords`, `main.information_schema_keywords`, `main.func_digest*` and `perfschema.*digest*`.
- Not built: the Router fuzzers (need libFuzzer) and the xplugin unit tests (not enabled in this build), which use the moved files or the changed `.cmake` path.
