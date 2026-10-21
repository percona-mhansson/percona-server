/* Copyright (c) 2026, Percona and/or its affiliates.

   This program is free software; you can redistribute it and/or modify
   it under the terms of the GNU General Public License, version 2.0,
   as published by the Free Software Foundation.

   This program is distributed in the hope that it will be useful,
   but WITHOUT ANY WARRANTY; without even the implied warranty of
   MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
   GNU General Public License, version 2.0, for more details.

   You should have received a copy of the GNU General Public License
   along with this program; if not, write to the Free Software
   Foundation, Inc., 51 Franklin St, Fifth Floor, Boston, MA 02110-1301  USA
*/

/*
  Unit tests for allocation failure handling in the authentication_fido_client
  plugin (Bug#39665344). The plugin allocates its buffers with
  new (std::nothrow), so a failed allocation has to be detected and reported
  to the caller instead of being dereferenced.
*/

#include <gtest/gtest.h>

#include <atomic>
#include <cstdlib>
#include <new>
#include <string>
#include <vector>

#include "base64.h"
#include "libmysql/authentication_fido/fido_assertion.h"
#include "libmysql/authentication_fido/fido_common.h"
#include "libmysql/authentication_fido/fido_registration.h"
#include "mysql_com.h" /* CHALLENGE_LENGTH */

/*
  Number of arrays allocated with new[] and not yet released with delete[].
  Lets a test check that the code under test releases every array it
  allocates, also without Valgrind.
*/
static std::atomic<long> live_arrays{0};

void *operator new[](std::size_t size) {
  void *ptr = std::malloc(size ? size : 1);
  if (ptr == nullptr) throw std::bad_alloc();
  ++live_arrays;
  return ptr;
}

void operator delete[](void *ptr) noexcept {
  if (ptr == nullptr) return;
  --live_arrays;
  std::free(ptr);
}

void operator delete[](void *ptr, std::size_t) noexcept {
  ::operator delete[](ptr);
}

/*
  While true, every nothrow new[] in this binary fails. Otherwise the
  allocation is forwarded to the throwing operator new[], so that memory is
  still released with the matching operator delete[].
*/
static bool fail_nothrow_new = false;

/*
  When >= 0, the number of nothrow new[] calls that still succeed before
  every following one fails. Lets a test target the N-th allocation.
*/
static int nothrow_new_successes_left = -1;

void *operator new[](std::size_t size, const std::nothrow_t &) noexcept {
  if (fail_nothrow_new) return nullptr;
  if (nothrow_new_successes_left == 0) return nullptr;
  if (nothrow_new_successes_left > 0) --nothrow_new_successes_left;
  try {
    return ::operator new[](size);
  } catch (...) {
    return nullptr;
  }
}

void operator delete[](void *ptr, const std::nothrow_t &) noexcept {
  ::operator delete[](ptr);
}

/* Definitions normally provided by fido_client_plugin.cc. */
plugin_messages_callback mc = nullptr;
/* Last message reported by the code under test. */
static std::string last_plugin_message;
void get_plugin_messages(const std::string &msg, message_type) {
  last_plugin_message = msg;
}

namespace fido_client_unittest {

class Fail_nothrow_new_guard {
 public:
  Fail_nothrow_new_guard() { fail_nothrow_new = true; }
  ~Fail_nothrow_new_guard() { fail_nothrow_new = false; }
};

/*
  Tools like Valgrind replace the global allocation functions, in which case
  the replacement above is not used and allocation failures cannot be
  simulated.
*/
static bool can_simulate_alloc_failure() {
  Fail_nothrow_new_guard guard;
  /* volatile keeps the compiler from eliding the allocation. */
  char *volatile ptr = new (std::nothrow) char[1];
  if (ptr == nullptr) return true;
  delete[] ptr;
  return false;
}

#define SKIP_IF_ALLOC_FAILURE_NOT_SIMULATED() \
  if (!can_simulate_alloc_failure())          \
  GTEST_SKIP() << "nothrow operator new[] replacement is not active"

/*
  Valgrind also replaces new[] and delete[] unless it runs with
  --soname-synonyms=somalloc=nouserintercepts. The live_arrays counter is then
  not updated, and leaks are reported by Valgrind instead.
*/
static bool can_count_arrays() {
  long before = live_arrays;
  /* volatile keeps the compiler from eliding the allocation. */
  char *volatile ptr = new char[1];
  bool counted = live_arrays == before + 1;
  delete[] ptr;
  return counted;
}

static void append_length_encoded(std::vector<unsigned char> &buf,
                                  const std::string &data) {
  unsigned char len[9];
  unsigned char *end = net_store_length(len, data.size());
  buf.insert(buf.end(), len, end);
  buf.insert(buf.end(), data.begin(), data.end());
}

TEST(FidoClient, AssertionSignedChallenge) {
  fido_prepare_assert assert_ctx;
  unsigned char *buf = nullptr;
  size_t len = 0;
  /* Without a signed assertion authdata and signature are empty. */
  EXPECT_FALSE(assert_ctx.get_signed_challenge(&buf, len));
  ASSERT_NE(nullptr, buf);
  EXPECT_EQ(2U, len);
  delete[] buf;
}

TEST(FidoClient, AssertionSignedChallengeAllocFailure) {
  SKIP_IF_ALLOC_FAILURE_NOT_SIMULATED();
  fido_assertion assertion;
  unsigned char *buf = nullptr;
  size_t len = 1;
  bool ret;
  {
    Fail_nothrow_new_guard guard;
    ret = assertion.get_signed_challenge(&buf, len);
  }
  EXPECT_TRUE(ret);
  EXPECT_EQ(nullptr, buf);
  EXPECT_EQ(0U, len);
}

TEST(FidoClient, RegistrationParseChallengeAllocFailure) {
  SKIP_IF_ALLOC_FAILURE_NOT_SIMULATED();
  std::vector<unsigned char> raw;
  append_length_encoded(raw, std::string(CHALLENGE_LENGTH, 'x'));
  append_length_encoded(raw, "mysql.example.com");
  append_length_encoded(raw, "user@localhost");

  std::string encoded(base64_needed_encoded_length(raw.size()), '\0');
  base64_encode(raw.data(), raw.size(), &encoded[0]);

  /*
    The first nothrow allocation is the relying party ID buffer, so
    registration has to fail before any FIDO device is looked up.
  */
  fido_registration registration;
  bool ret;
  {
    Fail_nothrow_new_guard guard;
    ret = registration.make_credentials(encoded.c_str());
  }
  EXPECT_TRUE(ret);
}

class Fail_nothrow_new_after_guard {
 public:
  explicit Fail_nothrow_new_after_guard(int successes) {
    nothrow_new_successes_left = successes;
  }
  ~Fail_nothrow_new_after_guard() { nothrow_new_successes_left = -1; }
};

static std::string registration_challenge(size_t scramble_len,
                                          const std::string &rp,
                                          const std::string &user) {
  std::vector<unsigned char> raw;
  append_length_encoded(raw, std::string(scramble_len, 'x'));
  append_length_encoded(raw, rp);
  append_length_encoded(raw, user);
  std::string encoded(base64_needed_encoded_length(raw.size()), '\0');
  base64_encode(raw.data(), raw.size(), &encoded[0]);
  return encoded;
}

/*
  A corrupt registration challenge must be rejected before any FIDO device is
  looked up, and the buffer holding the decoded challenge must be released on
  every error path of fido_make_cred::parse_challenge().

  PS-XXXXX: the decoded challenge leaked when the challenge, relying party ID
  or user name length was invalid.
*/
TEST(FidoClient, RegistrationCorruptChallengeNoLeak) {
  const bool counted = can_count_arrays();
  struct {
    size_t scramble_len;
    size_t rp_len;
    size_t user_len;
  } cases[] = {{0, 10, 10},
               {CHALLENGE_LENGTH - 1, 10, 10},
               {CHALLENGE_LENGTH + 1, 10, 10},
               {CHALLENGE_LENGTH, 256, 10},
               {CHALLENGE_LENGTH, 10, 281}};
  for (const auto &c : cases) {
    std::string encoded =
        registration_challenge(c.scramble_len, std::string(c.rp_len, 'r'),
                               std::string(c.user_len, 'u'));
    fido_registration registration;
    last_plugin_message.clear();
    long before = live_arrays;
    EXPECT_TRUE(registration.make_credentials(encoded.c_str()));
    if (counted) {
      EXPECT_EQ(before, live_arrays.load())
          << "leak: " << c.scramble_len << " " << c.rp_len << " " << c.user_len;
    }
    EXPECT_EQ("Registration failed. Challenge received is corrupt.",
              last_plugin_message)
        << c.scramble_len << " " << c.rp_len << " " << c.user_len;
  }
}

/*
  The relying party ID and user name buffers are the first and the second
  nothrow allocation of the registration. A failure of either one must be
  reported before any FIDO device is looked up, without leaking the decoded
  challenge.
*/
TEST(FidoClient, RegistrationParseChallengeAllocFailureNoLeak) {
  SKIP_IF_ALLOC_FAILURE_NOT_SIMULATED();
  const bool counted = can_count_arrays();
  std::string encoded = registration_challenge(
      CHALLENGE_LENGTH, "mysql.example.com", "user@localhost");
  for (int successes = 0; successes < 2; successes++) {
    fido_registration registration;
    last_plugin_message.clear();
    long before = live_arrays;
    bool ret;
    {
      Fail_nothrow_new_after_guard guard(successes);
      ret = registration.make_credentials(encoded.c_str());
    }
    EXPECT_TRUE(ret) << successes;
    if (counted) {
      EXPECT_EQ(before, live_arrays.load()) << "leak: " << successes;
    }
    EXPECT_EQ("Registration failed. Challenge received is corrupt.",
              last_plugin_message)
        << successes;
  }
}

}  // namespace fido_client_unittest
