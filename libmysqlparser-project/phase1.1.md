# Phase 1.1: the `LexerContext` interface

Plan item: [plan.md](plan.md), Phase 1, step 1.

The lexer now gets everything from a new `LexerContext` interface instead of `THD`. Server behavior is unchanged: the server's implementation forwards every call to `THD`.

## What changed

- **New interface:** [parser/lexer_context.h](../parser/lexer_context.h) defines `LexerContext`. It starts the new `parser/` directory, which later phases fill with the rest of the parser. It only depends on `lex_string.h` and a forward-declared `CHARSET_INFO`. It can't be copied, and every function that returns a value is `[[nodiscard]]`. It provides:
  - settings: `sql_mode()`, `charset()`, `default_collation_for_utf8mb4()`, `server_version()`
  - memory: `alloc()`, `strmake()`, `convert_string()`
  - one warning callback per kind of warning the lexer raises: deprecated syntax, nested comment, no space after a version comment, deprecated charset, deprecated collation
  - two events: `on_comment()` and `parse_optimizer_hints()`
- **`Lex_input_stream`** ([sql/sql_lex.h](../sql/sql_lex.h)): `THD *m_thd` is now `LexerContext *m_context`. `init()` takes the context, and `body_utf8_start()` and `body_utf8_append_literal()` no longer take a `THD`.
- **`lex_one_token()`, `get_text()`, `find_keyword()` and the other helpers** ([sql/sql_lex.cc](../sql/sql_lex.cc)) take or reach only the `Lex_input_stream`. The version-comment check uses `server_version()` instead of the compile-time `MYSQL_VERSION_ID`.
- **`ServerLexerContext`** ([sql/server_lexer_context.h](../sql/server_lexer_context.h), [.cc](../sql/server_lexer_context.cc)) forwards each call to `THD`. `Parser_state` owns one and passes it to `m_lip` in `init()`.
- **`body_utf8_append_literal()`** now stops if `convert_string()` fails, instead of copying from a string that wasn't set. With the server's implementation this only happens when memory runs out, and the old code then copied 0 bytes, so nothing observable changes.
- **Callers:** the only one outside the lexer that needed a change was `sp_head::set_body_start` ([sql/sp_head.cc](../sql/sp_head.cc)).

## Differences from the plan's wording

- **Optimizer hints:** the hints grammar ([sql/sql_hints.yy](../sql/sql_hints.yy)) still needs `THD`, so hint parsing is a hook. The lexer finds `/*+` and calls `parse_optimizer_hints()`, and the server's implementation runs the existing `Hint_scanner` code. A client without hint support can return false, and the lexer then reads the hint as an ordinary comment.
- **No digest sink yet:** `m_digest` stays as it is. It doesn't depend on `THD`, and putting the digest behind a sink interface is Phase 1, step 3.
- **No error callback:** the lexer never raises errors itself. It returns `ABORT_SYM` and the parser reports them.
- **Still on `THD`:** `my_sql_parser_lex()`, the entry point Bison calls. It checks whether the session has been killed or disconnected and reads the parser's diagnostics area. That's server work and stays in `sql/` when the lexer moves into `parser/` (Phase 1, step 4).

## Testing

- `mysqld` builds and links in a debug build.
- 32 MTR tests pass: `main.parser*`, `comments`, `ansi`, `sql_mode`, `keywords`, `dollar_identifier`, `deprecated_features`, `opt_hints*`, `ctype_utf8/ucs/latin1`, `sp*`, `trigger`, `view`, `ps`, `signal`, and `perfschema.*digest*`.
- `main.deprecation_56` was skipped because it needs `$VALIDATE_PASSWORD`.
- Golden corpus ([Phase 0.2](plan0.2.md)): all 438,047 statements give the same results as the baseline, both with the default `sql_mode` and with the lexer modes. `compare` ignored 2 statements: the stack-overrun error in the deep-join tests now reports 16 more bytes of stack in use (1028848 instead of 1028832). The error itself is unchanged; see [Build-dependent messages](plan0.2.md#build-dependent-messages).
- Not run yet: the full MTR suite.
- `clang-format` was not available, so the code was formatted by hand.
