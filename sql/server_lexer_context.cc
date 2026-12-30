/* Copyright (c) 2026 Percona LLC and/or its affiliates. All rights reserved.

   This program is free software; you can redistribute it and/or
   modify it under the terms of the GNU General Public License
   as published by the Free Software Foundation; version 2 of
   the License.

   This program is distributed in the hope that it will be useful,
   but WITHOUT ANY WARRANTY; without even the implied warranty of
   MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
   GNU General Public License for more details.

   You should have received a copy of the GNU General Public License
   along with this program; if not, write to the Free Software
   Foundation, Inc., 51 Franklin St, Fifth Floor, Boston, MA  02110-1301  USA */

#include "sql/server_lexer_context.h"

#include "mysql_version.h"
#include "mysqld_error.h"
#include "parser/lexer_yystype.h"
#include "sql/derror.h"
#include "sql/sql_class.h"
#include "sql/sql_error.h"
#include "sql/sql_lex.h"
#include "sql/sql_lex_hints.h"
#include "sql/system_variables.h"

class PT_hint_list;

extern int my_hint_parser_parse(THD *thd, Hint_scanner *scanner,
                                PT_hint_list **ret);

LexerContext::sql_mode_t ServerLexerContext::sql_mode() const {
  return m_thd->variables.sql_mode;
}

const CHARSET_INFO *ServerLexerContext::charset() const {
  return m_thd->charset();
}

const CHARSET_INFO *ServerLexerContext::default_collation_for_utf8mb4() const {
  return m_thd->variables.default_collation_for_utf8mb4;
}

unsigned long ServerLexerContext::server_version() const {
  return MYSQL_VERSION_ID;
}

void *ServerLexerContext::alloc(size_t size) { return m_thd->alloc(size); }

bool ServerLexerContext::convert_string(LEX_STRING *to,
                                        const CHARSET_INFO *to_cs,
                                        const char *from, size_t from_length,
                                        const CHARSET_INFO *from_cs) {
  return m_thd->convert_string(to, to_cs, from, from_length, from_cs);
}

void ServerLexerContext::warn_deprecated_syntax(const char *old_syntax,
                                                const char *replacement) {
  if (replacement == nullptr)
    push_deprecated_warn_no_replacement(m_thd, old_syntax);
  else
    push_deprecated_warn(m_thd, old_syntax, replacement);
}

void ServerLexerContext::warn_nested_comment() {
  push_warning(m_thd, Sql_condition::SL_WARNING,
               ER_WARN_DEPRECATED_SYNTAX_NO_REPLACEMENT,
               ER_THD(m_thd, ER_WARN_DEPRECATED_NESTED_COMMENT_SYNTAX));
}

void ServerLexerContext::warn_no_space_after_version_comment() {
  push_warning(m_thd, Sql_condition::SL_WARNING,
               ER_WARN_NO_SPACE_VERSION_COMMENT,
               ER_THD(m_thd, ER_WARN_NO_SPACE_VERSION_COMMENT));
}

void ServerLexerContext::warn_deprecated_charset(const CHARSET_INFO *cs,
                                                 const char *alias) {
  ::warn_on_deprecated_charset(m_thd, cs, alias);
}

void ServerLexerContext::warn_deprecated_collation(
    const CHARSET_INFO *collation) {
  ::warn_on_deprecated_collation(m_thd, collation);
}

void ServerLexerContext::on_comment() { m_thd->m_parser_state->add_comment(); }

bool ServerLexerContext::parse_optimizer_hints(Lex_input_stream *lip) {
  Hint_scanner hint_scanner(m_thd, lip->yylineno, lip->get_ptr(),
                            lip->get_end_of_query() - lip->get_ptr(),
                            lip->m_digest);
  PT_hint_list *hint_list = nullptr;
  const int rc = my_hint_parser_parse(m_thd, &hint_scanner, &hint_list);
  if (rc == 2) return true;  // Bison's internal OOM error
  if (rc == 1) {
    /*
      This branch is for 2 cases:
      1. YYABORT in the hint parser grammar (we use it to process OOM errors),
      2. open commentary error.
    */
    lip->start_token();  // adjust error message text pointer to "/*+"
    return true;
  }
  lip->yylineno = hint_scanner.get_lineno();
  lip->yySkipn(hint_scanner.get_ptr() - lip->get_ptr());
  lip->yylval->optimizer_hints = hint_list;   // NULL in case of syntax error
  lip->m_digest = hint_scanner.get_digest();  // NULL is digest buf. is full.
  return false;
}
