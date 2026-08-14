################################################################################
#
# Insert padding rows in separate transactions until the current redo block is
# complete, so it is written using the current redo encryption mode and a later
# mode change cannot affect it.
#
# Parameters:
#
#   $redo_marker_pk
#     Primary key of the next row to insert. It is incremented for every row.
#
# Table t1 (a INT PRIMARY KEY, b CHAR(64)) must exist, and the log_lsn_current
# monitor counter must be enabled.
#
################################################################################

--disable_query_log
--let $_redo_block_no = `SELECT COUNT DIV 512 FROM INFORMATION_SCHEMA.INNODB_METRICS WHERE NAME = 'log_lsn_current'`
--let $_redo_current_block_no = $_redo_block_no
while ($_redo_current_block_no == $_redo_block_no) {
  --eval INSERT INTO t1 VALUES ($redo_marker_pk, REPEAT('-', 64))
  --inc $redo_marker_pk
  --let $_redo_current_block_no = `SELECT COUNT DIV 512 FROM INFORMATION_SCHEMA.INNODB_METRICS WHERE NAME = 'log_lsn_current'`
}
--enable_query_log
