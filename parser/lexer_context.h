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
#include <cstdint>
#include <cstring>

#include "lex_string.h"

class Lex_input_stream;
struct CHARSET_INFO;

/**
  Everything the SQL lexer needs from its environment.

  Lex_input_stream and lex_one_token() reach the outside world only
  through this interface. They do not know about THD, so the lexer can run
  without a server session. The server provides ServerLexerContext
  (sql/server_lexer_context.h), which forwards every call to a THD. Other
  clients, such as a standalone parser library or Router, can provide their own
  implementation.

  The lexer calls the configuration getters while it scans, not only once
  at the start, so an implementation must return the same values for the
  whole statement.

  The lexer holds a pointer to its context, so contexts cannot be copied.
*/
class LexerContext {
 public:
  /** Same representation as the server's sql_mode system variable. */
  using sql_mode_t = uint64_t;

  LexerContext() = default;
  LexerContext(const LexerContext &) = delete;
  LexerContext &operator=(const LexerContext &) = delete;
  virtual ~LexerContext() = default;

  /// @name Configuration
  /// @{

  /**
    The sql_mode bits that change how text is tokenized: MODE_ANSI_QUOTES,
    MODE_PIPES_AS_CONCAT, MODE_NO_BACKSLASH_ESCAPES, MODE_IGNORE_SPACE and
    MODE_HIGH_NOT_PRECEDENCE. Other bits are ignored.
  */
  [[nodiscard]] virtual sql_mode_t sql_mode() const = 0;

  /** The character set of the statement text. */
  [[nodiscard]] virtual const CHARSET_INFO *charset() const = 0;

  /**
    The collation that the introducer _utf8mb4 stands for. Usually
    utf8mb4_0900_ai_ci.
  */
  [[nodiscard]] virtual const CHARSET_INFO *default_collation_for_utf8mb4()
      const = 0;

  /**
    The version that version comments (/ *!NNNNN ... * /) are compared
    against, in the same format as MYSQL_VERSION_ID. The body of the comment
    is lexed as SQL if its version is less than or equal to this value.
  */
  [[nodiscard]] virtual unsigned long server_version() const = 0;

  /// @}

  /// @name Memory
  /// @{

  /**
    Allocate memory for token text. The memory must stay valid for as long
    as the tokens are used. The lexer never frees it.

    @return the memory, or nullptr if out of memory.
  */
  [[nodiscard]] virtual void *alloc(size_t size) = 0;

  /**
    Copy @p length bytes from @p str into memory from alloc(), and add a
    terminating null byte.

    @return the copy, or nullptr if out of memory.
  */
  [[nodiscard]] char *strmake(const char *str, size_t length) {
    auto *to = static_cast<char *>(alloc(length + 1));
    if (to == nullptr) return nullptr;
    if (length > 0) memcpy(to, str, length);
    to[length] = '\0';
    return to;
  }

  /**
    Convert a string to another character set, into memory from alloc().

    @param[out] to          The converted string.
    @param      to_cs       The character set to convert to.
    @param      from        The string to convert.
    @param      from_length The length of @p from in bytes.
    @param      from_cs     The character set of @p from.

    @retval false OK
    @retval true  Error. @p to is not set.
  */
  [[nodiscard]] virtual bool convert_string(LEX_STRING *to,
                                            const CHARSET_INFO *to_cs,
                                            const char *from,
                                            size_t from_length,
                                            const CHARSET_INFO *from_cs) = 0;

  /// @}

  /// @name Warnings
  ///
  /// The lexer never fails a statement with an error of its own. It returns
  /// an ABORT_SYM or an unexpected token and lets the parser report the
  /// syntax error. These calls report problems that do not stop lexing.
  /// @{

  /**
    Deprecated syntax was used.

    @param old_syntax   The deprecated syntax.
    @param replacement  What to use instead, or nullptr if there is no
                        replacement.
  */
  virtual void warn_deprecated_syntax(const char *old_syntax,
                                      const char *replacement) = 0;

  /** A comment was opened inside another comment. */
  virtual void warn_nested_comment() = 0;

  /** The version number of a version comment is not followed by a space. */
  virtual void warn_no_space_after_version_comment() = 0;

  /**
    A character set introducer named a character set that may be
    deprecated.

    @param cs     The character set.
    @param alias  The name that was used for it.
  */
  virtual void warn_deprecated_charset(const CHARSET_INFO *cs,
                                       const char *alias) = 0;

  /** A COLLATE clause named a collation that may be deprecated. */
  virtual void warn_deprecated_collation(const CHARSET_INFO *collation) = 0;

  /// @}

  /// @name Events
  /// @{

  /** The lexer skipped a comment, of any kind. */
  virtual void on_comment() = 0;

  /**
    Parse an optimizer hint comment.

    The lexer calls this after a hintable keyword (SELECT, INSERT, ...)
    when the next non-blank text in @p lip is "/ *+". On success the
    implementation must advance @p lip past the comment, set
    lip->yylval->optimizer_hints, and update lip->yylineno and
    lip->m_digest.

    An implementation that does not support hints can return false and
    leave @p lip as it is. The lexer then reads the hint as an ordinary
    comment.

    @retval false OK
    @retval true  Error. The lexer returns ABORT_SYM.
  */
  [[nodiscard]] virtual bool parse_optimizer_hints(Lex_input_stream *lip) = 0;

  /// @}
};
