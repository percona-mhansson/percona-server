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

#pragma once

#include <cstddef>

#include "lex_string.h"
#include "parser/lexer_context.h"

class Lex_input_stream;
class THD;
struct CHARSET_INFO;

/**
  The server's LexerContext: takes settings and memory from a session and
  reports warnings to it.

  Parser_state owns one and points its Lex_input_stream to it.
*/
class ServerLexerContext final : public LexerContext {
 public:
  ServerLexerContext() = default;
  ServerLexerContext(const ServerLexerContext &) = delete;
  ServerLexerContext &operator=(const ServerLexerContext &) = delete;
  ~ServerLexerContext() override = default;

  /** The session to forward to. Must be set before the lexer runs. */
  void set_thd(THD *thd) { m_thd = thd; }

  [[nodiscard]] sql_mode_t sql_mode() const override;
  [[nodiscard]] const CHARSET_INFO *charset() const override;
  [[nodiscard]] const CHARSET_INFO *default_collation_for_utf8mb4()
      const override;
  [[nodiscard]] unsigned long server_version() const override;
  [[nodiscard]] void *alloc(size_t size) override;
  [[nodiscard]] bool convert_string(LEX_STRING *to, const CHARSET_INFO *to_cs,
                                    const char *from, size_t from_length,
                                    const CHARSET_INFO *from_cs) override;
  void warn_deprecated_syntax(const char *old_syntax,
                              const char *replacement) override;
  void warn_nested_comment() override;
  void warn_no_space_after_version_comment() override;
  void warn_deprecated_charset(const CHARSET_INFO *cs,
                               const char *alias) override;
  void warn_deprecated_collation(const CHARSET_INFO *collation) override;
  void on_comment() override;
  [[nodiscard]] bool parse_optimizer_hints(Lex_input_stream *lip) override;

 private:
  THD *m_thd{nullptr};
};
