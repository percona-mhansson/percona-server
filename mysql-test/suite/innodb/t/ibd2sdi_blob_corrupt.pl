# Usage: ibd2sdi_blob_corrupt.pl <src.ibd> <dst.ibd> <mode> [page_size]
# Copies a tablespace (16k pages unless page_size is given) and corrupts
# its SDI BLOB chain.
#
# Modes for uncompressed SDI BLOB pages (page type 18). The part length is
# stored at FIL_PAGE_DATA + LOB_HDR_PART_LEN and the next page number at
# FIL_PAGE_DATA + LOB_HDR_NEXT_PAGE_NO:
#   too_big      - first BLOB page: part length exceeds both the page
#                  payload and the remaining BLOB length
#   payload      - first BLOB page: part length is one byte larger than the
#                  page payload, but smaller than the remaining BLOB length
#   payload_huge - first BLOB page: part length exceeds the size of a page
#                  buffer, but is smaller than the remaining BLOB length
#   too_long     - last BLOB page: part length exceeds the remaining length
#   zero         - first BLOB page: part length is zero
#   zero_last    - last BLOB page: part length is zero
#   next_low     - first BLOB page: next page number points to a page
#                  which cannot hold SDI BLOB data
#   next_oob     - first BLOB page: next page number is beyond the end of
#                  the tablespace
#   short_chain  - first BLOB page: next page number is FIL_NULL, so the
#                  chain ends before the whole BLOB is read
#   extra_page   - last BLOB page: next page number points back to the
#                  first BLOB page, so the chain is longer than the BLOB
#   first_low    - SDI record: the external field reference points to a
#                  page which cannot hold SDI BLOB data
#
# Modes for compressed SDI BLOB pages (page type 19):
#   zblob_next_low - first BLOB page: next page number (FIL_PAGE_NEXT)
#                    points to a page which is not a compressed BLOB page,
#                    so fewer bytes are inflated than expected
use strict;
use warnings;

my ($src, $dst, $mode, $psz) = @ARGV;
$psz = 16384 unless defined $psz;
open(my $in, "<:raw", $src) or die "open $src: $!";
local $/;
my $data = <$in>;
close($in);

# FIL_PAGE_TYPE
sub page_type {
  my ($p) = @_;
  return unpack("n", substr($data, $p * $psz + 24, 2));
}

my $blob_type = ($mode =~ /^zblob_/) ? 19 : 18;
my @blob;
for (my $p = 0; $p * $psz < length($data); $p++) {
  push @blob, $p if page_type($p) == $blob_type;
}
die "No SDI BLOB pages found" if @blob < 2;

# Usable payload of an uncompressed BLOB page: page size minus FIL_PAGE_DATA,
# LOB_HDR_SIZE and FIL_PAGE_DATA_END.
my $avail = $psz - 38 - 8 - 8;

sub set_part_len {
  my ($p, $v) = @_;
  substr($data, $p * $psz + 38, 4) = pack("N", $v);
}

sub set_next {
  my ($p, $v) = @_;
  substr($data, $p * $psz + 42, 4) = pack("N", $v);
}

if ($mode eq "too_big") {
  set_part_len($blob[0], 0x7fffffff);
} elsif ($mode eq "payload") {
  set_part_len($blob[0], $avail + 1);
} elsif ($mode eq "payload_huge") {
  set_part_len($blob[0], 70000);
} elsif ($mode eq "too_long") {
  set_part_len($blob[-1], $avail);
} elsif ($mode eq "zero") {
  set_part_len($blob[0], 0);
} elsif ($mode eq "zero_last") {
  set_part_len($blob[-1], 0);
} elsif ($mode eq "next_low") {
  set_next($blob[0], 2);
} elsif ($mode eq "next_oob") {
  set_next($blob[0], 0x7ffffff0);
} elsif ($mode eq "short_chain") {
  set_next($blob[0], 0xffffffff);
} elsif ($mode eq "extra_page") {
  set_next($blob[-1], $blob[0]);
} elsif ($mode eq "first_low") {
  # The external field reference in the SDI record starts with the space id,
  # the first BLOB page number and the offset FIL_PAGE_DATA of the BLOB
  # header. Look for it in the SDI index pages (page type 17853).
  my $space = unpack("N", substr($data, 34, 4));
  my $ref = pack("NNN", $space, $blob[0], 38);
  my $found = 0;
  for (my $p = 0; $p * $psz < length($data); $p++) {
    next unless page_type($p) == 17853;
    my $pos = index(substr($data, $p * $psz, $psz), $ref);
    next if $pos < 0;
    substr($data, $p * $psz + $pos + 4, 4) = pack("N", 2);
    $found++;
  }
  die "Found $found external field references, expected 1" if $found != 1;
} elsif ($mode eq "zblob_next_low") {
  # FIL_PAGE_NEXT
  substr($data, $blob[0] * $psz + 12, 4) = pack("N", 1);
} else {
  die "Unknown mode $mode";
}

open(my $out, ">:raw", $dst) or die "open $dst: $!";
print $out $data;
close($out);
