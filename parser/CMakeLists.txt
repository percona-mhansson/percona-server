# Copyright (c) 2026 Percona LLC and/or its affiliates. All rights reserved.
#
# This program is free software; you can redistribute it and/or modify
# it under the terms of the GNU General Public License, version 2.0,
# as published by the Free Software Foundation.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License, version 2.0, for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program; if not, write to the Free Software
# Foundation, Inc., 51 Franklin St, Fifth Floor, Boston, MA 02110-1301  USA

# The SQL parser, being moved out of sql/ step by step.
# See libmysqlparser-project/plan.md.
#
# This directory holds the keyword tables and the build-time generators
# that turn them into headers. The headers are written to the binary
# directory and included as "parser/<name>.h".

MY_CHECK_CXX_COMPILER_WARNING("-Wmissing-profile" HAS_MISSING_PROFILE)
IF(HAS_MISSING_PROFILE)
  # These are compile-time tools.
  ADD_COMPILE_FLAGS(
    gen_keyword_list.cc
    gen_lex_hash.cc
    gen_lex_token.cc
    COMPILE_FLAGS ${HAS_MISSING_PROFILE})
ENDIF()

# gen_lex_hash: the keyword hash tables, lex_hash.h, from lex.h.
MYSQL_ADD_EXECUTABLE(gen_lex_hash gen_lex_hash.cc SKIP_INSTALL)

ADD_CUSTOM_COMMAND(
  OUTPUT ${CMAKE_CURRENT_BINARY_DIR}/lex_hash.h
  COMMAND gen_lex_hash > lex_hash.h
  DEPENDS gen_lex_hash
)

# gen_lex_token: the token strings for digests, lex_token.h.
# Make sure sql_yacc.h is generated before compiling gen_lex_token.
MYSQL_ADD_EXECUTABLE(gen_lex_token
  gen_lex_token.cc
  DEPENDENCIES GenServerSource
  SKIP_INSTALL
  )

ADD_CUSTOM_COMMAND(
  OUTPUT ${CMAKE_CURRENT_BINARY_DIR}/lex_token.h
  COMMAND gen_lex_token > lex_token.h
  DEPENDS gen_lex_token
)

# gen_keyword_list: the keyword list for INFORMATION_SCHEMA.KEYWORDS,
# keyword_list.h. It reads the grammar to find the reserved words.
# Make sure sql_yacc.h is generated before compiling gen_keyword_list.
MYSQL_ADD_EXECUTABLE(gen_keyword_list
  gen_keyword_list.cc
  DEPENDENCIES GenServerSource
  LINK_LIBRARIES ext::icu
  SKIP_INSTALL
  )

IF(WITH_LTO OR CMAKE_COMPILER_FLAG_WITH_LTO)
  TARGET_COMPILE_OPTIONS(gen_keyword_list PRIVATE "-fno-lto")
ENDIF()

ADD_CUSTOM_COMMAND(
  OUTPUT ${CMAKE_CURRENT_BINARY_DIR}/keyword_list.h
  COMMAND gen_keyword_list ${CMAKE_SOURCE_DIR}/sql/sql_yacc.yy
    > ${CMAKE_CURRENT_BINARY_DIR}/keyword_list.h
  DEPENDS gen_keyword_list
)

MY_ADD_CUSTOM_TARGET(
  GenLexHash
  DEPENDS ${CMAKE_CURRENT_BINARY_DIR}/lex_hash.h
)

MY_ADD_CUSTOM_TARGET(
  GenDigestServerSource
  DEPENDS ${CMAKE_CURRENT_BINARY_DIR}/lex_token.h
)

MY_ADD_CUSTOM_TARGET(
  GenKeywordList
  DEPENDS ${CMAKE_CURRENT_BINARY_DIR}/keyword_list.h
)

ADD_DEPENDENCIES(clang_tidy_prerequisites GenLexHash)
