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
   Foundation, Inc., 51 Franklin St, Fifth Floor, Boston, MA 02110-1301  USA
*/

/*
  Regression test for Bug#39740347 (mysql/mysql-server@c27715fe9d5):
  "Heap out of bounds read in WebAuthn assertion challenge parsing via an
  undersized server packet".

  The FIDO client authentication plugin parses the assertion challenge the
  server sends during authentication. The packet carries length-encoded
  fields (32-byte challenge, relying-party id, credential id). Before the
  fix, fido_prepare_assert::parse_challenge() trusted those length fields
  and copied the advertised number of bytes without checking they were
  contained in the received packet, so an undersized packet from a
  malicious or tampered server caused a heap over-read on the client.

  These tests drive fido_assertion::prepare_assert() - the same public entry
  point the client plugin calls on the server's challenge - with crafted
  buffers and assert it reports every truncated/oversized packet as corrupt
  (returns true) while accepting a well-formed one (returns false). Run under
  AddressSanitizer against the unfixed parser, the "CVE packet" case below
  produces a heap-buffer-overflow READ; with the fix it is rejected cleanly.
  prepare_assert() only parses the challenge; it reaches the FIDO device
  solely in sign_challenge(), which this test never calls, so the test needs
  neither a device nor a server-side authentication_fido plugin.
*/

#include <cstring>
#include <string>
#include <vector>

#include <gtest/gtest.h>

#include "mysql_com.h"  /* CHALLENGE_LENGTH, RELYING_PARTY_ID_LENGTH */

#include "fido_assertion.h"
#include "fido_common.h"

/*
  Symbols defined in fido_client_plugin.cc, which this test does not link.
  The challenge parser only reaches get_plugin_messages() on the corrupt path.
*/
plugin_messages_callback mc = nullptr;
void get_plugin_messages(const std::string &, message_type) {}

namespace fido_challenge_parse_unittest {

/*
  MySQL net length encoding, as net_field_length_ll() in fido_common.h decodes
  it: values < 251 occupy a single byte; a leading 252 / 253 / 254 announces a
  2 / 3 / 8 byte little-endian length that follows; 251 is the NULL marker.
*/
static void append_le(std::vector<unsigned char> &p, unsigned long long v,
                      int bytes) {
  for (int i = 0; i < bytes; i++)
    p.push_back(static_cast<unsigned char>((v >> (8 * i)) & 0xFF));
}

static void append_length(std::vector<unsigned char> &p,
                          unsigned long long len) {
  if (len < 251) {
    p.push_back(static_cast<unsigned char>(len));
  } else if (len < (1ULL << 16)) {
    p.push_back(252);
    append_le(p, len, 2);
  } else if (len < (1ULL << 24)) {
    p.push_back(253);
    append_le(p, len, 3);
  } else {
    p.push_back(254);
    append_le(p, len, 8);
  }
}

/* Valid challenge + relying party, then a credential id of cred_len bytes. */
static std::vector<unsigned char> packet_with_cred_len(size_t cred_len) {
  std::vector<unsigned char> p;
  append_length(p, CHALLENGE_LENGTH);
  p.insert(p.end(), CHALLENGE_LENGTH, 0xAB);
  const char *rp = "sakila";
  append_length(p, 6);
  p.insert(p.end(), rp, rp + 6);
  append_length(p, cred_len);
  p.insert(p.end(), cred_len, 0xCD);
  return p;
}

static std::vector<unsigned char> challenge_bytes() {
  return std::vector<unsigned char>(CHALLENGE_LENGTH, 0xAB);
}

/* A valid packet: 32-byte challenge, relying party "sakila", 16-byte cred. */
static std::vector<unsigned char> well_formed_packet() {
  std::vector<unsigned char> p;
  append_length(p, CHALLENGE_LENGTH);
  auto c = challenge_bytes();
  p.insert(p.end(), c.begin(), c.end());
  const char *rp = "sakila";
  append_length(p, 6);
  p.insert(p.end(), rp, rp + 6);
  append_length(p, 16);
  for (int i = 0; i < 16; i++) p.push_back(0xCD);
  return p;
}

/*
  Call prepare_assert() through whichever signature the tree has, so this one
  test compiles against both the fixed API, prepare_assert(ptr, len), and the
  unfixed API, prepare_assert(ptr). The two-argument overload is preferred
  when present (int beats long in overload resolution). Against the unfixed
  parser, built under AddressSanitizer, the truncated/oversized packets below
  make the parser read past the buffer and ASAN aborts the run: that is the
  Bug#39740347 reproduction. With the fix, every case is rejected cleanly.
*/
template <class T>
static auto call_prepare(T &a, const unsigned char *p, size_t n, int)
    -> decltype(a.prepare_assert(p, n)) {
  return a.prepare_assert(p, n);
}
template <class T>
static auto call_prepare(T &a, const unsigned char *p, size_t n, long)
    -> decltype(a.prepare_assert(p)) {
  (void)n;
  return a.prepare_assert(p);
}

static bool parse(const std::vector<unsigned char> &p) {
  fido_assertion a;
  return call_prepare(a, p.data(), p.size(), 0);
}

/* Parse an explicit (pointer, length) pair - lets a caller pass a non-null
   buffer together with a length that differs from the buffer's own size. */
static bool parse(const unsigned char *p, size_t n) {
  fido_assertion a;
  return call_prepare(a, p, n, 0);
}

/* Well-formed packet whose relying-party id field is rp_len bytes long. */
static std::vector<unsigned char> packet_with_rp_len(unsigned long rp_len) {
  std::vector<unsigned char> p;
  append_length(p, CHALLENGE_LENGTH);
  auto c = challenge_bytes();
  p.insert(p.end(), c.begin(), c.end());
  append_length(p, rp_len);
  for (unsigned long i = 0; i < rp_len; i++) p.push_back('a');
  append_length(p, 16);
  for (int i = 0; i < 16; i++) p.push_back(0xCD);
  return p;
}

TEST(FidoChallengeParse, WellFormedAccepted) {
  EXPECT_FALSE(parse(well_formed_packet()));
}

TEST(FidoChallengeParse, EmptyBufferRejected) {
  std::vector<unsigned char> p;
  EXPECT_TRUE(parse(p));
}

/*
  Null buffer: an empty std::vector's data() may be nullptr, but that is not
  guaranteed, so pass a real nullptr to pin the parser's explicit null check.
*/
TEST(FidoChallengeParse, NullBufferRejected) {
  EXPECT_TRUE(parse(nullptr, 0));
}

/*
  Zero length, non-null buffer: gets past the null check above and drives the
  length guard instead. The first field read sees no bytes available (the end
  pointer equals the start) and must reject.
*/
TEST(FidoChallengeParse, ZeroLengthNonNullBufferRejected) {
  const unsigned char buf[1] = {0};
  EXPECT_TRUE(parse(buf, 0));
}

TEST(FidoChallengeParse, ChallengeBytesTruncatedRejected) {
  std::vector<unsigned char> p;
  append_length(p, CHALLENGE_LENGTH); /* claims 32 */
  for (int i = 0; i < 5; i++) p.push_back(0xAB); /* has 5 */
  EXPECT_TRUE(parse(p));
}

TEST(FidoChallengeParse, ChallengeLengthNot32Rejected) {
  std::vector<unsigned char> p;
  append_length(p, 16);
  for (int i = 0; i < 16; i++) p.push_back(0xAB);
  EXPECT_TRUE(parse(p));
}

/*
  The CVE packet: a valid challenge followed by a relying-party length field
  claiming 200 bytes, with the packet ending immediately after. The unfixed
  parser memcpy()s 200 bytes past the buffer (ASAN heap-buffer-overflow);
  the fixed parser rejects it.
*/
TEST(FidoChallengeParse, RelyingPartyLengthPastEndRejected) {
  std::vector<unsigned char> p;
  append_length(p, CHALLENGE_LENGTH);
  auto c = challenge_bytes();
  p.insert(p.end(), c.begin(), c.end());
  append_length(p, 200); /* no rp bytes present */
  EXPECT_TRUE(parse(p));
}

TEST(FidoChallengeParse, RelyingPartyLengthTooLargeRejected) {
  std::vector<unsigned char> p;
  append_length(p, CHALLENGE_LENGTH);
  auto c = challenge_bytes();
  p.insert(p.end(), c.begin(), c.end());
  append_length(p, 300); /* > RELYING_PARTY_ID_LENGTH (255) */
  EXPECT_TRUE(parse(p));
}

/*
  Boundary at the relying-party id limit: a fully well-formed packet whose
  relying-party id is exactly RELYING_PARTY_ID_LENGTH (255) bytes is accepted,
  while one byte over the limit (256) is rejected. The over-limit case is
  caught by the length check before any data is copied, so no rp bytes are
  needed in that packet.
*/
TEST(FidoChallengeParse, RelyingPartyLengthAtLimitAccepted) {
  EXPECT_FALSE(parse(packet_with_rp_len(RELYING_PARTY_ID_LENGTH))); /* 255 */
}

TEST(FidoChallengeParse, RelyingPartyLengthOverLimitRejected) {
  std::vector<unsigned char> p;
  append_length(p, CHALLENGE_LENGTH);
  auto c = challenge_bytes();
  p.insert(p.end(), c.begin(), c.end());
  append_length(p, RELYING_PARTY_ID_LENGTH + 1); /* 256 > 255 limit */
  EXPECT_TRUE(parse(p));
}

/*
  Same limit, but the packet is otherwise complete: all 256 relying-party
  bytes and the credential id are present. The rejection must come from the
  length limit alone, not from the packet running out.
*/
TEST(FidoChallengeParse, RelyingPartyOverLimitWithBytesPresentRejected) {
  EXPECT_TRUE(parse(packet_with_rp_len(RELYING_PARTY_ID_LENGTH + 1)));
}

/*
  Length-prefix encodings beyond the single-byte form. The credential id has
  no upper bound, so it is the field that can legitimately carry a 2-byte
  (leading 252) or 3-byte (leading 253) length and must still be accepted.
*/
TEST(FidoChallengeParse, CredentialTwoByteLengthPrefixAccepted) {
  EXPECT_FALSE(parse(packet_with_cred_len(300))); /* 252 xx xx */
}

TEST(FidoChallengeParse, CredentialThreeByteLengthPrefixAccepted) {
  EXPECT_FALSE(parse(packet_with_cred_len(70000))); /* 253 xx xx xx */
}

/* The NULL-length marker (251) is not a valid challenge length. */
TEST(FidoChallengeParse, NullLengthMarkerRejected) {
  std::vector<unsigned char> p = {251};
  EXPECT_TRUE(parse(p));
}

/*
  Malformed length prefixes: the leading byte announces a multi-byte length
  but the packet ends before the length bytes themselves. The unfixed parser
  decodes the missing bytes from past the buffer; the fix checks that the
  whole prefix fits before decoding it.
*/
TEST(FidoChallengeParse, TwoByteLengthPrefixTruncatedRejected) {
  std::vector<unsigned char> p = {252}; /* needs 2 more bytes, has none */
  EXPECT_TRUE(parse(p));
}

TEST(FidoChallengeParse, ThreeByteLengthPrefixTruncatedRejected) {
  std::vector<unsigned char> p = {253, CHALLENGE_LENGTH}; /* needs 3, has 1 */
  EXPECT_TRUE(parse(p));
}

TEST(FidoChallengeParse, EightByteLengthPrefixTruncatedRejected) {
  std::vector<unsigned char> p = {254, CHALLENGE_LENGTH, 0, 0}; /* needs 8 */
  EXPECT_TRUE(parse(p));
}

/* A truncated prefix deeper in the packet, on the credential-id field. */
TEST(FidoChallengeParse, CredentialLengthPrefixTruncatedRejected) {
  std::vector<unsigned char> p;
  append_length(p, CHALLENGE_LENGTH);
  auto c = challenge_bytes();
  p.insert(p.end(), c.begin(), c.end());
  const char *rp = "sakila";
  append_length(p, 6);
  p.insert(p.end(), rp, rp + 6);
  p.push_back(253); /* 3-byte length announced, packet ends here */
  p.push_back(0x10);
  EXPECT_TRUE(parse(p));
}

/*
  A complete 8-byte prefix claiming a huge credential id with no data behind
  it: the length decodes fine, the bounds check against the packet end must
  reject it.
*/
TEST(FidoChallengeParse, CredentialEightByteLengthPastEndRejected) {
  std::vector<unsigned char> p;
  append_length(p, CHALLENGE_LENGTH);
  auto c = challenge_bytes();
  p.insert(p.end(), c.begin(), c.end());
  const char *rp = "sakila";
  append_length(p, 6);
  p.insert(p.end(), rp, rp + 6);
  p.push_back(254);
  append_le(p, 1ULL << 40, 8); /* claims 1 TiB, provides nothing */
  EXPECT_TRUE(parse(p));
}

TEST(FidoChallengeParse, CredentialBytesTruncatedRejected) {
  std::vector<unsigned char> p;
  append_length(p, CHALLENGE_LENGTH);
  auto c = challenge_bytes();
  p.insert(p.end(), c.begin(), c.end());
  const char *rp = "sakila";
  append_length(p, 6);
  p.insert(p.end(), rp, rp + 6);
  append_length(p, 16);                 /* claims 16 cred bytes */
  for (int i = 0; i < 4; i++) p.push_back(0xCD); /* has 4 */
  EXPECT_TRUE(parse(p));
}

}  // namespace fido_challenge_parse_unittest
