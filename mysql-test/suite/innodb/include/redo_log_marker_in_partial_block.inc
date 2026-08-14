################################################################################
#
# Insert a row filled with a single-character marker in the open transaction
# of the current connection, so that the whole marker is at the end of the
# last, partially filled redo block. The transaction is left open, so no commit
# redo is appended after the marker.
#
# Parameters:
#
#   $redo_marker
#     Single-character marker.
#
#   $redo_marker_pk
#     Primary key of the next row to insert. It is incremented for every row.
#
#   $redo_marker_wait_for_flush
#     If set, wait until the redo up to the marker is flushed, so it is kept
#     when the server is killed.
#
# Table t1 (a INT PRIMARY KEY, b CHAR(64)) must exist, and the log_lsn_current
# and log_lsn_last_flush monitor counters must be enabled.
#
################################################################################

--disable_query_log
--let $_redo_marker_done = 0
while (!$_redo_marker_done) {
  # Insert padding rows until the next row fits into the current redo block.
  # At least one padding row is inserted, so the marker row is never the first
  # change of the transaction, which could also allocate an undo segment.
  --let $_redo_marker_offset = 512
  while ($_redo_marker_offset > 352) {
    --eval INSERT INTO t1 VALUES ($redo_marker_pk, REPEAT('-', 64))
    --inc $redo_marker_pk
    --let $_redo_marker_offset = `SELECT COUNT % 512 FROM INFORMATION_SCHEMA.INNODB_METRICS WHERE NAME = 'log_lsn_current'`
  }

  # The redo record of the insert ends with the row, which ends with the
  # marker. If the record did not cross a block boundary, the whole marker is
  # in the current partial block.
  --eval INSERT INTO t1 VALUES ($redo_marker_pk, REPEAT('$redo_marker', 64))
  --inc $redo_marker_pk
  --let $_redo_marker_lsn = `SELECT COUNT FROM INFORMATION_SCHEMA.INNODB_METRICS WHERE NAME = 'log_lsn_current'`
  --let $_redo_marker_done = `SELECT $_redo_marker_lsn % 512 >= $_redo_marker_offset + 64`
}
--enable_query_log

if ($redo_marker_wait_for_flush) {
  --let $wait_condition = SELECT COUNT >= $_redo_marker_lsn FROM INFORMATION_SCHEMA.INNODB_METRICS WHERE NAME = 'log_lsn_last_flush'
  --source include/wait_condition.inc
}
--let $redo_marker_wait_for_flush =

--echo # Marker $redo_marker is at the end of the last partial redo block.
