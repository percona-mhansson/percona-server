# ==== Purpose ====
#
# Execute a statement with the slow query log written to a file and check
# that the SET line logged before it carries last_insert_id and insert_id
# values of 20 characters each, the largest values longlong10_to_str()
# writes. With these values and the timestamp the SET line is longer than
# the 80-byte buffer File_query_log::write_slow() used for it.
#
# ==== Usage ====
#
# --let $statement = STATEMENT
# [--let $wait_condition = QUERY]
# --source t/slow_log_large_insert_ids.inc
#
# Parameters:
#
#   $statement
#     The statement to log. It must be logged with 20-character
#     last_insert_id and insert_id values.
#
#   $wait_condition
#     If set, wait until QUERY returns 1 before checking the log. Use it
#     when the statement makes another thread log the checked statement.

--let $slow_log_file = $MYSQLTEST_VARDIR/tmp/slow_log_large_insert_ids.log

SET @save_slow_query_log_file = @@global.slow_query_log_file;
SET @save_slow_query_log = @@global.slow_query_log;
SET @save_log_output = @@global.log_output;
SET @save_long_query_time = @@session.long_query_time;

--replace_result $MYSQLTEST_VARDIR MYSQLTEST_VARDIR
--eval SET GLOBAL slow_query_log_file = '$slow_log_file'
SET GLOBAL log_output = 'FILE';
SET GLOBAL slow_query_log = ON;
SET SESSION long_query_time = 0;

--eval $statement
if ($wait_condition)
{
  --source include/wait_condition.inc
}

SET SESSION long_query_time = @save_long_query_time;
SET GLOBAL slow_query_log = @save_slow_query_log;
SET GLOBAL log_output = @save_log_output;
SET GLOBAL slow_query_log_file = @save_slow_query_log_file;

--let $assert_text = The SET line is logged in full with 20-character values
--let $assert_file = $slow_log_file
--let $assert_select = ^SET last_insert_id=-[0-9]{19},insert_id=-[0-9]{19},timestamp=[0-9]+;\$
--let $assert_count = 1
--source include/assert_grep.inc

--remove_file $slow_log_file
