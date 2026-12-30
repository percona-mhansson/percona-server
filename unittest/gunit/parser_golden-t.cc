/* Copyright (c) 2026, Percona and/or its affiliates.

   This program is free software; you can redistribute it and/or modify
   it under the terms of the GNU General Public License, version 2.0,
   as published by the Free Software Foundation.

   This program is designed to work with certain software (including
   but not limited to OpenSSL) that is licensed under separate terms,
   as designated in a particular file or component or in included license
   documentation.  The authors of MySQL hereby grant you an additional
   permission to link the program and your derivative works with the
   separately licensed software that they have either included with
   the program or referenced in the documentation.

   This program is distributed in the hope that it will be useful,
   but WITHOUT ANY WARRANTY; without even the implied warranty of
   MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
   GNU General Public License, version 2.0, for more details.

   You should have received a copy of the GNU General Public License
   along with this program; if not, write to the Free Software
   Foundation, Inc., 51 Franklin St, Fifth Floor, Boston, MA 02110-1301  USA */

/**
  @file parser_golden-t.cc

  Recorder for the parser golden corpus, driven by
  libmysqlparser-project/scripts/parser_golden_corpus.py (see there for the
  overall picture).

  The test is skipped unless PARSER_GOLDEN is set in the environment. It then
  reads statements from stdin, each as "<byte length>\n<bytes>\n", and for
  each statement writes one line to stdout:

    @golden \t index \t status \t tokens \t digest_text \t digest \t errno
            \t sqlstate \t message \t warnings

  with \\, TAB, LF and CR escaped in the text fields.

  - tokens: the token stream of a lexer-only pass over the statement, as
    space separated NAME@start,end. NAME is the keyword for keyword tokens
    (first spelling in symbols[]), otherwise the digest spelling of the token
    (lex_token_array) with spaces replaced by '_', or #number as a last
    resort. start/end are byte offsets of the raw token; the end includes
    whitespace the lexer skipped, e.g. with IGNORE_SPACE.
  - digest_text, digest: the normalized statement text and its hash, as
    computed while parsing with parse_sql(), the same function the server
    uses.
  - errno, sqlstate, message: the error raised by parsing, or 0, "", "".
  - warnings: every warning and note raised by parsing, as "code message"
    entries separated by \x1e.

  PARSER_GOLDEN_SQL_MODE selects the sql_mode, as a comma separated list of
  mode names where DEFAULT stands for the server default. Without
  NO_ENGINE_SUBSTITUTION (part of DEFAULT), statements naming an engine crash
  the recorder, because the unit test environment has no default engine.

  The current database is "test" and lower_case_table_names is 0.

  Every statement is parsed with a fresh LEX and MEM_ROOT, so one statement
  cannot influence the next. Nothing is executed.
*/

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include <cctype>
#include <algorithm>
#include <iostream>
#include <map>
#include <string>
#include <vector>

#include "gtest/gtest.h"

#include "my_sys.h"
#include "mysql/components/service.h"
#include "mysql/strings/m_ctype.h"
#include "parser/lex_token.h"
#include "parser/sql_digest.h"
#include "parser/sql_digest_stream.h"
#include "sql/mysqld.h"
#include "sql/mysqld_cs.h"
#include "sql/parse_location.h"
#include "sql/set_var.h"
#include "sql/sql_class.h"
#include "sql/sql_error.h"
#include "sql/sql_lex.h"
#include "sql/sql_parse.h"
#include "sql/sql_yacc.h"
#include "sql/system_variables.h"
// After sql_lex.h, which includes parse_location.h before sql_yacc.h.
#include "parser/lex.h"
#include "unittest/gunit/test_utils.h"

extern lex_token_string lex_token_array[];

extern bool initialize_minimal_chassis(SERVICE_TYPE_NO_CONST(registry) *
                                       *registry);
extern bool deinitialize_minimal_chassis(SERVICE_TYPE_NO_CONST(registry) *
                                         registry);

namespace parser_golden {

using my_testing::Server_initializer;

/// Upper bound on the number of tokens recorded for a statement.
constexpr size_t MAX_TOKENS = 1000000;

struct Mode_name {
  const char *name;
  sql_mode_t bits;
};

const Mode_name mode_names[] = {
    {"REAL_AS_FLOAT", MODE_REAL_AS_FLOAT},
    {"PIPES_AS_CONCAT", MODE_PIPES_AS_CONCAT},
    {"ANSI_QUOTES", MODE_ANSI_QUOTES},
    {"IGNORE_SPACE", MODE_IGNORE_SPACE},
    {"ONLY_FULL_GROUP_BY", MODE_ONLY_FULL_GROUP_BY},
    {"NO_UNSIGNED_SUBTRACTION", MODE_NO_UNSIGNED_SUBTRACTION},
    {"NO_DIR_IN_CREATE", MODE_NO_DIR_IN_CREATE},
    {"ANSI", MODE_ANSI},
    {"NO_AUTO_VALUE_ON_ZERO", MODE_NO_AUTO_VALUE_ON_ZERO},
    {"NO_BACKSLASH_ESCAPES", MODE_NO_BACKSLASH_ESCAPES},
    {"STRICT_TRANS_TABLES", MODE_STRICT_TRANS_TABLES},
    {"STRICT_ALL_TABLES", MODE_STRICT_ALL_TABLES},
    {"NO_ZERO_IN_DATE", MODE_NO_ZERO_IN_DATE},
    {"NO_ZERO_DATE", MODE_NO_ZERO_DATE},
    {"ALLOW_INVALID_DATES", MODE_INVALID_DATES},
    {"ERROR_FOR_DIVISION_BY_ZERO", MODE_ERROR_FOR_DIVISION_BY_ZERO},
    {"TRADITIONAL", MODE_TRADITIONAL},
    {"HIGH_NOT_PRECEDENCE", MODE_HIGH_NOT_PRECEDENCE},
    {"NO_ENGINE_SUBSTITUTION", MODE_NO_ENGINE_SUBSTITUTION},
    {"PAD_CHAR_TO_FULL_LENGTH", MODE_PAD_CHAR_TO_FULL_LENGTH},
    {"TIME_TRUNCATE_FRACTIONAL", MODE_TIME_TRUNCATE_FRACTIONAL},
};

/**
  Parses a comma separated sql_mode list, where DEFAULT stands for
  default_mode. Returns false if a name is unknown.
*/
bool parse_sql_mode(const std::string &spec, sql_mode_t default_mode,
                    sql_mode_t *mode) {
  *mode = 0;
  size_t pos = 0;
  while (pos <= spec.size()) {
    size_t comma = spec.find(',', pos);
    if (comma == std::string::npos) comma = spec.size();
    std::string name = spec.substr(pos, comma - pos);
    for (auto &c : name) c = toupper(static_cast<unsigned char>(c));
    if (name == "DEFAULT") {
      *mode |= default_mode;
    } else if (!name.empty()) {
      bool found = false;
      for (const auto &m : mode_names) {
        if (name == m.name) {
          *mode |= m.bits;
          found = true;
          break;
        }
      }
      if (!found) {
        fprintf(stderr, "unknown sql_mode name: %s\n", name.c_str());
        return false;
      }
    }
    pos = comma + 1;
  }
  return true;
}

void append_escaped(std::string *out, const char *s, size_t length) {
  for (size_t i = 0; i < length; ++i) {
    switch (s[i]) {
      case '\\':
        out->append("\\\\");
        break;
      case '\t':
        out->append("\\t");
        break;
      case '\n':
        out->append("\\n");
        break;
      case '\r':
        out->append("\\r");
        break;
      default:
        out->push_back(s[i]);
    }
  }
}

void append_escaped(std::string *out, const std::string &s) {
  append_escaped(out, s.data(), s.size());
}

/// Keyword tokens of the main parser, named by their first spelling in
/// symbols[] (lex.h), e.g. DATABASE for both DATABASE and SCHEMA.
const std::map<int, std::string> &keyword_names() {
  static const std::map<int, std::string> names = [] {
    std::map<int, std::string> m;
    for (const SYMBOL &sym : symbols)
      if (sym.group & SG_MAIN_PARSER) m.emplace(sym.tok, sym.name);
    return m;
  }();
  return names;
}

/// Largest token number the lexer can return; lex_token_array covers it.
int max_token() {
  static const int max_tok = std::max<int>(TOK_UNUSED,
                                           keyword_names().rbegin()->first);
  return max_tok;
}

/**
  Names a token without using its number, which grammar changes may shift:
  keywords by their spelling, other tokens by their digest spelling, such as
  "(id)", "(num)" or "(".
*/
std::string token_name(int tok) {
  if (tok == END_OF_INPUT) return "END_OF_INPUT";
  if (tok == ABORT_SYM) return "ABORT_SYM";
  if (tok == DOLLAR_QUOTED_STRING_SYM) return "(dollar_quoted)";
  const auto it = keyword_names().find(tok);
  if (it != keyword_names().end()) return it->second;
  if (tok > 0 && tok <= max_token()) {
    const lex_token_string &t = lex_token_array[tok];
    std::string name(t.m_token_string, std::max(t.m_token_length, 0));
    bool printable = !name.empty() && name != "(unknown)";
    for (auto &c : name) {
      if (c == ' ') c = '_';
      if (!isgraph(static_cast<unsigned char>(c))) printable = false;
    }
    if (printable) return name;
  }
  return "#" + std::to_string(tok);
}

/**
  Gives the THD a private LEX, MEM_ROOT and digest buffer for the duration of
  one statement, and restores the THD afterwards. Modeled on
  Thd_parse_modifier in item_strfunc.cc (STATEMENT_DIGEST()).
*/
class Statement_scope {
 public:
  Statement_scope(THD *thd, uchar *token_buffer)
      : m_thd(thd),
        m_arena(&m_mem_root, Query_arena::STMT_REGULAR_EXECUTION),
        m_saved_lex(thd->lex),
        m_saved_digest(thd->m_digest) {
    thd->m_digest = &m_digest_state;
    m_digest_state.reset(token_buffer, get_max_digest_length());

    Query_arena tmp;
    thd->swap_query_arena(m_arena, &tmp);
    m_arena.set_query_arena(tmp);

    thd->lex = &m_lex;
    lex_start(thd);
    thd->get_stmt_da()->reset_diagnostics_area();
    thd->get_stmt_da()->reset_condition_info(thd);
  }

  ~Statement_scope() {
    lex_end(&m_lex);
    m_thd->lex = m_saved_lex;
    m_thd->free_items();
    m_thd->set_query_arena(m_arena);
    m_thd->m_parser_state = nullptr;
    m_thd->m_digest = m_saved_digest;
    m_thd->get_stmt_da()->reset_diagnostics_area();
    m_thd->get_stmt_da()->reset_condition_info(m_thd);
    m_thd->clear_error();
  }

  sql_digest_state *digest() { return &m_digest_state; }

 private:
  THD *m_thd;
  MEM_ROOT m_mem_root;
  Query_arena m_arena;
  LEX *m_saved_lex;
  LEX m_lex;
  sql_digest_state m_digest_state;
  sql_digest_state *m_saved_digest;
};

/// Silences everything raised during the lexer-only pass.
class Silence_all : public Internal_error_handler {
 public:
  bool handle_condition(THD *, uint, const char *,
                        Sql_condition::enum_severity_level *,
                        const char *) override {
    return true;
  }
};

/// Lexer-only pass: the tokens the lexer produces for the whole statement.
std::string lex_tokens(THD *thd, uchar *token_buffer, const std::string &sql) {
  Statement_scope scope(thd, token_buffer);
  Parser_state ps;
  if (ps.init(thd, sql.data(), sql.size())) return "";
  ps.m_lip.multi_statements = false;
  // Not initialized by Parser_state; parse_sql() sets it explicitly too.
  ps.m_lip.m_digest = nullptr;
  thd->m_parser_state = &ps;
  const char *base = ps.m_lip.get_buf();

  Silence_all silence;
  thd->push_internal_handler(&silence);
  std::string out;
  for (size_t n = 0; n < MAX_TOKENS; ++n) {
    MY_SQL_PARSER_STYPE yylval;
    POS pos;
    const int tok = my_sql_parser_lex(&yylval, &pos, thd);
    if (!out.empty()) out.push_back(' ');
    out += token_name(tok);
    out += "@" + std::to_string(pos.raw.start - base) + "," +
           std::to_string(pos.raw.end - base);
    if (tok == END_OF_INPUT || tok == ABORT_SYM || tok <= 0) break;
  }
  thd->pop_internal_handler();
  return out;
}

struct Parse_result {
  std::string status;
  std::string digest_text;
  std::string digest;
  uint error = 0;
  std::string sqlstate;
  std::string message;
  std::string warnings;
};

/// Full parse with parse_sql(), recording digest and diagnostics.
Parse_result parse(THD *thd, uchar *token_buffer, const std::string &sql) {
  Parse_result r;
  Statement_scope scope(thd, token_buffer);
  Parser_state ps;
  if (ps.init(thd, sql.data(), sql.size())) {
    r.status = "error";
    r.message = "Parser_state::init failed";
    return r;
  }
  ps.m_lip.multi_statements = false;
  ps.m_input.m_has_digest = true;
  ps.m_input.m_compute_digest = true;

  const bool failed = parse_sql(thd, &ps, nullptr);

  const sql_digest_storage *storage = &scope.digest()->m_digest_storage;
  String text;
  compute_digest_text(storage, &text);
  r.digest_text.assign(text.ptr(), text.length());
  uchar hash[DIGEST_HASH_SIZE];
  compute_digest_hash(storage, hash);
  char hex[DIGEST_HASH_TO_STRING_LENGTH + 1];
  DIGEST_HASH_TO_STRING(hash, hex);
  r.digest.assign(hex, DIGEST_HASH_TO_STRING_LENGTH);

  Diagnostics_area *da = thd->get_stmt_da();
  if (da->is_error()) {
    r.error = da->mysql_errno();
    r.sqlstate = da->returned_sqlstate();
    r.message = da->message_text();
  }
  r.status = (failed || da->is_error()) ? "error" : "ok";

  Diagnostics_area::Sql_condition_iterator it = da->sql_conditions();
  const Sql_condition *cond;
  while ((cond = it++)) {
    if (cond->severity() == Sql_condition::SL_ERROR) continue;
    if (!r.warnings.empty()) r.warnings.push_back('\x1e');
    r.warnings += std::to_string(cond->mysql_errno());
    r.warnings.push_back(' ');
    r.warnings.append(cond->message_text(), cond->message_octet_length());
  }
  return r;
}

bool read_statement(std::istream &in, std::string *sql) {
  std::string header;
  if (!std::getline(in, header)) return false;
  if (header.empty()) return false;
  const size_t length = std::stoul(header);
  sql->resize(length);
  in.read(sql->data(), length);
  if (static_cast<size_t>(in.gcount()) != length) return false;
  in.get();  // the newline after the statement
  return true;
}

class ParserGolden : public ::testing::Test {
 protected:
  void SetUp() override { m_initializer.SetUp(); }
  void TearDown() override { m_initializer.TearDown(); }

  Server_initializer m_initializer;
};

TEST_F(ParserGolden, Record) {
  if (getenv("PARSER_GOLDEN") == nullptr)
    GTEST_SKIP() << "set PARSER_GOLDEN to record; see "
                    "libmysqlparser-project/scripts/parser_golden_corpus.py";

  // Done by mysqld at startup but not by the unit test setup:
  // - make_cmd() consults the command flags,
  // - ~sp_head() looks up a service in the component registry.
  init_sql_command_flags();
  const bool own_registry = srv_registry == nullptr;
  if (own_registry) ASSERT_FALSE(initialize_minimal_chassis(&srv_registry));
  // The server detects lower_case_table_names from the data directory; with
  // several recorders sharing it, the detection races. Alias uniqueness
  // checks in the parser depend on it, so fix it to the Linux default.
  lower_case_table_names = 0;
  table_alias_charset = &my_charset_bin;

  THD *thd = m_initializer.thd();
  // A current database, so that unqualified table names do not fail with
  // ER_NO_DB_ERROR and hide what the parser does with the rest.
  ASSERT_FALSE(thd->set_db(LEX_CSTRING{STRING_WITH_LEN("test")}));

  const char *mode_spec = getenv("PARSER_GOLDEN_SQL_MODE");
  if (mode_spec != nullptr) {
    sql_mode_t mode;
    ASSERT_TRUE(parse_sql_mode(mode_spec, thd->variables.sql_mode, &mode));
    // ANSI and TRADITIONAL imply other modes, as with SET sql_mode.
    thd->variables.sql_mode = expand_sql_mode(mode, thd);
  }

  // The unit test framework replaces the server's error hook with one that
  // fails the test on any error. Parse errors are what we want to record, so
  // route errors into the THD's diagnostics area as the server does.
  const ErrorHandlerFunctionPointer saved_hook = error_handler_hook.load();
  error_handler_hook.store(my_message_sql);

  std::vector<uchar> token_buffer(get_max_digest_length());
  std::ios::sync_with_stdio(false);
  std::string sql;
  std::string line;
  for (size_t index = 0; read_statement(std::cin, &sql); ++index) {
    // std::string keeps a NUL after the data, which the lexer needs.
    const std::string tokens = lex_tokens(thd, token_buffer.data(), sql);
    const Parse_result r = parse(thd, token_buffer.data(), sql);

    line.assign("@golden\t");
    line += std::to_string(index);
    line += "\t" + r.status + "\t" + tokens + "\t";
    append_escaped(&line, r.digest_text);
    line += "\t" + r.digest + "\t" + std::to_string(r.error) + "\t";
    append_escaped(&line, r.sqlstate);
    line += "\t";
    append_escaped(&line, r.message);
    line += "\t";
    append_escaped(&line, r.warnings);
    line += "\n";
    fwrite(line.data(), 1, line.size(), stdout);
    // Flush per statement so that the driver knows which statement crashed.
    fflush(stdout);
  }

  error_handler_hook.store(saved_hook);
  if (own_registry) {
    deinitialize_minimal_chassis(srv_registry);
    srv_registry = nullptr;
  }
}

}  // namespace parser_golden
