# Copyright (c) 2026, Percona and/or its affiliates.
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

# Same conditions as for libmysql/authentication_fido.
IF(NOT WITH_AUTHENTICATION_CLIENT_PLUGINS OR NOT FIDO_FOUND)
  RETURN()
ENDIF()

MYSQL_ADD_EXECUTABLE(fido_client-t
  fido_client-t.cc
  ${CMAKE_SOURCE_DIR}/libmysql/authentication_fido/fido_assertion.cc
  ${CMAKE_SOURCE_DIR}/libmysql/authentication_fido/fido_registration.cc
  ADD_TEST fido_client
  LINK_LIBRARIES gunit_small ext::fido
  )
