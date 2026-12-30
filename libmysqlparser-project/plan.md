# Plan: extracting the MySQL parser into a standalone library

## What the code looks like today

- **The grammar depends on the whole server.** [sql/sql_yacc.yy](sql/sql_yacc.yy) is 19.5k lines and has about 130 `#include`s. They cover `sql_class.h`, `handler.h`, `item_*.h`, `sp_head.h`, `mysqld.h`, `rpl_replica.h`, `sql_plugin.h`, the data dictionary types, and more. About 390 references go to `thd`/`YYTHD`, about 385 to `Lex->`/`Select->`, and about 1000 create parse tree nodes.
- **The parse tree is only partly separate from semantic analysis.** The `PT_*` nodes in [parse_tree_nodes.h](sql/parse_tree_nodes.h), [parse_tree_items.h](sql/parse_tree_items.h) and others are a real intermediate layer. But many grammar actions still build `Item`, `LEX`, `Query_block`, `sp_head`/`sp_pcontext` and `Sql_cmd_*` directly. `Parse_context` ([parse_tree_node_base.h:426](sql/parse_tree_node_base.h#L426)) holds `THD*` and `Query_block*`, so `contextualize()` is server-side work, not parsing.
- **The lexer depends on `THD`.** `Lex_input_stream` ([sql_lex.h:3483](sql/sql_lex.h#L3483)) holds `THD*`. It reads `sql_mode` (ANSI_QUOTES, PIPES_AS_CONCAT, NO_BACKSLASH_ESCAPES, IGNORE_SPACE, HIGH_NOT_PRECEDENCE), the connection charset, the server version for `/*!NNNNN */` comments, and the statement digest state. [sql_lex.cc](sql/sql_lex.cc) has about 72 `thd->` uses.
- **Code generators:** `gen_lex_hash`, `gen_lex_token` and `gen_keyword_list` run at build time and depend on the generated `sql_yacc.h`. The hints grammar [sql_hints.yy](sql/sql_hints.yy) is a second Bison parser.
- **Router already copies the lexer.** [router/src/routing/src/](router/src/routing/src/) has `sql_lexer.cc` and `sql_lexer_thd.{h,cc}`, which supply a fake THD. They compile `sql/sql_lex_hash.cc` and depend on `GenServerSource`. This shows both that people need a standalone lexer and how costly the current coupling is.
- **Other consumers:** the parser service ([include/mysql/service_parser.h](include/mysql/service_parser.h), [sql/parser_service.cc](sql/parser_service.cc)), the rewriter plugins, digests and Performance Schema, and gunit tests ([parsertest.h](unittest/gunit/parsertest.h), which needs a full server fixture).

## Goal and non-goals

**Goal:** a `libmysqlparser` (static, and optionally shared) that turns SQL text, `sql_mode`, a charset and a version into a syntax tree, a token stream and a digest. It must not depend on `THD`, `Item`, `LEX`, the handler layer or the data dictionary. The server becomes one client of it.

**Non-goals for now:** a stable public ABI, or moving name resolution and semantic checks into the library.

## Phases

### Phase 0: Inventory and safety net (about 2–3 weeks)
1. Write a script that lists, for each grammar rule, every server symbol its action uses (`thd`, `Lex`, `Item_*`, `sp_*`, `Sql_cmd_*`, sysvars, `push_warning`, `my_error`). Classify each action as one of:
   - pure `PT_` construction
   - creates an `Item` or `LEX` directly
   - semantic check or error
   - SP-context manipulation
   - depends on runtime state (sysvars, plugin readiness, `sql_mode`)
2. Build a **golden corpus**: all statements from mysql-test (`.test` files and the `.result` echoes), plus a fuzz corpus. For each statement record the token stream, the digest text and hash, and the error code or position. Every later phase must reproduce these exactly.
3. Use the `bison -Wcounterexamples` conflict count as a CI gate, so the grammar's conflict state cannot change silently.

### Phase 1: Build a standalone lexer (about 1–2 months)
1. Add a `LexerContext` interface to replace `THD*` in `Lex_input_stream`. It goes into a new `parser/` top-level directory ([parser/lexer_context.h](parser/lexer_context.h)); the server's implementation, `ServerLexerContext`, stays in `sql/`. It supplies `sql_mode` bits, the charset, the server version, warning and error callbacks, and a memory allocator.
2. Move the keyword tables (`lex.h`, `sql_lex_hash`, `lex_token`) and the code generators into `parser/`. The token numbers stay in the grammar's `%token` declarations: they are already explicit and frozen, so the generators keep taking them from Bison's `sql_yacc.h`.
3. Move digest computation ([parser/sql_digest.cc](parser/sql_digest.cc)) into `parser/`. It doesn't depend on Performance Schema, which only receives the finished digest; its one server dependency is the `max_digest_length` global, which stays in the server.
4. Split the lexer out of [sql_lex.h](sql/sql_lex.h) and [sql_lex.cc](sql/sql_lex.cc), where it is mixed with `LEX`, and move it into `parser/` as the `mysqlparser_lexer` CMake target. This covers `Lex_input_stream`, `lex_one_token()` and its helpers. `my_sql_parser_lex()`, the entry point Bison calls, stays in `sql/`, because it checks the session's kill state and diagnostics area.

### Phase 2: Make every grammar action build only `PT_*` nodes (the bulk of the work; 6–12 months, can be done step by step)
1. Work through the Phase 0 inventory one statement family at a time, roughly in this order: DML, then DDL, admin and SET, then replication, then SP and triggers. For each action:
   - Replace direct `Item_*` creation with `PTI_*`/`PT_*` nodes. Most expressions already go through `PTI_`.
   - Move `LEX`/`Sql_cmd_*` population into `make_cmd()` or `do_contextualize()`, which already exist for SELECT and much DDL.
   - Move semantic errors out of the grammar into contextualization. Keep only purely syntactic errors in the parser.
   - Replace runtime lookups (sysvars, `plugin_is_ready`, `sql_mode` checks in actions) with either syntax-only tree nodes or a narrow `Parser_hooks` callback.
2. **Stored programs** are the hardest part. Today `sp_head`/`sp_pcontext` and SP instructions are built during parsing. Add `PT_sp_body`/`PT_sp_statement` nodes for the parser to produce, and generate the `sp_instr` list in a separate pass afterwards. This needs its own design document.
3. Replace `YYTHD->mem_root` with an arena that the library owns or that the caller provides. The server passes its `MEM_ROOT` through this.
4. Each PR changes one family of rules, must keep the golden corpus identical, and has to pass the full MTR suite. This makes the work reviewable and safe to merge onto 8.4, 9.x and upstream merges.

### Phase 3: Move the code and set the dependency rule (about 1 month)
1. Add the CMake target `mysqlparser` to `parser/`, next to `mysqlparser_lexer` from Phase 1. It contains `sql_yacc.yy`, `sql_hints.yy`, the `PT_*` declarations (data only) and the digest code.
2. Split each `parse_tree_*.h` into two parts:
   - node definitions, which go into the library
   - `do_contextualize`/`make_cmd` implementations, which stay in `sql/` as free functions or a visitor
   
   This is the main structural change. A visitor (`Parse_tree_contextualizer` in `sql/`) is cleaner than virtual methods that refer to `THD`.
3. Enforce the rule in CI: `parser/` may include only `include/`, `mysys`/`strings` (charset and allocator) and its own headers. An include-what-you-use check or a CMake `INTERFACE` check should fail the build if anything under `sql/` is pulled in.
4. Keep `USE_BISON_RESULTS_FROM_MAKE_DIST` and the source-tarball packaging of the generated `.cc` files working.

### Phase 4: Public API, tooling and consumers (about 1–2 months)
1. Write a small C++ API, `mysqlparser::parse(text, Options{sql_mode, charset, version}) → Result{tree, errors, digest}`, plus a token iterator and a tree visitor.
2. Optionally add a C wrapper so the library can be used from other languages.
3. Move the parser service ([parser_service.cc](sql/parser_service.cc)) and the query rewriter onto the library where they don't need server semantics.
4. Add tests that run without a server: gunit tests that parse the golden corpus without starting mysqld, and a fuzzer (OSS-Fuzz style) on the library alone.
5. Optionally add a `mysqlparse` CLI that dumps the tree or tokens, for tools and debugging.

## Risks and mitigations

| Risk | Mitigation |
|---|---|
| Merge conflicts with upstream Oracle changes to `sql_yacc.yy` on every release | Change only actions, never rule structure. Upstream for the 8.4/9.x trees then merges mostly cleanly. Keep a script that maps upstream rule changes to the new nodes. |
| Behavior changes in error messages and positions | Golden corpus with exact error codes and positions; compare MTR `.result` files. |
| Performance cost from an extra tree-to-semantics pass | Most statements already go through PT then contextualize. Measure with sysbench point selects and a parse-only microbenchmark in every phase. |
| Rewriting stored procedure parsing | Do it last, behind its own design document. If needed, keep SP bodies on the current in-grammar path for a while, with a flagged split. |
| Grammar actions that depend on `sql_mode` or version | Pass these as explicit `Options`, which also makes them testable. |

## Suggested first deliverables
1. The Phase 0 action-inventory script and the golden corpus harness. These are cheap, low-risk and show the real size of Phase 2.
2. The `LexerContext` refactor and the `mysqlparser_lexer` target. This gives value on its own and tries the approach on the smallest part of the parser.

## Future work

This is a downstream fork, so changes to components the fork doesn't otherwise modify are left out of the phases above. Each one adds merge conflicts on every upstream release. They are better proposed upstream once the library exists.

- **Router:** drop `sql_lexer_thd.*` and the copied lexer in [router/src/routing/src/](router/src/routing/src/), and link `mysqlparser_lexer` instead (after Phase 1). This would prove the lexer boundary with a real second consumer.
  It would also remove the forwarding files that Phase 1.2 left at the old paths for Router: [sql/lex.h](sql/lex.h), [sql/sql_lex_hash.h](sql/sql_lex_hash.h) and [sql/sql_lex_hash.cc](sql/sql_lex_hash.cc).
