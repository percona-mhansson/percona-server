# Run a remote clone that sends COM_ACK with an invalid locator engine type
# and check that the donor rejects the COM_ACK.
#
# The recipient sees the ACK connection closed by the donor as a network
# error and restarts the clone, which sends the invalid COM_ACK again. Keep
# the debug point set until the clone is killed and reaped, so that no restart
# can finish the clone. The CLONE INSTANCE error depends on the restart phase
# hit by KILL, so it is not logged.
#
# The donor keeps the killed clone until its task notices the closed
# connection, so the server is restarted at the end. Otherwise the next clone
# could fail with ER_CLONE_TOO_MANY_CONCURRENT_CLONES.
#
# Parameters:
#   $ack_debug_point - recipient debug point that corrupts the COM_ACK locator
#   $CLONE_DATADIR, $HOST, $PORT, $USER - clone command arguments

--let $ack_reject_from = FROM performance_schema.error_log WHERE ERROR_CODE = 'MY-013273' AND DATA LIKE '%COM_ACK: Storage Ack: error: %Wrong Clone RPC: Init ACK length%'
--let $ack_rejects = `SELECT COUNT(*) $ack_reject_from`

--eval SET GLOBAL DEBUG = '+d,$ack_debug_point'

--connect (con_clone, localhost, root,,)
--let $clone_conn_id = `SELECT CONNECTION_ID()`
--replace_result $CLONE_DATADIR CLONE_DATADIR $HOST HOST $PORT PORT $USER USER
--send_eval CLONE INSTANCE FROM $USER@$HOST:$PORT IDENTIFIED BY '' DATA DIRECTORY = '$CLONE_DATADIR'

--connection default
--let $wait_condition = SELECT COUNT(*) > $ack_rejects $ack_reject_from
--source include/wait_condition.inc

--replace_result $clone_conn_id CLONE_CONN_ID
--eval KILL QUERY $clone_conn_id

--connection con_clone
--disable_result_log
--error ER_QUERY_INTERRUPTED, ER_NET_READ_ERROR, ER_CLONE_DONOR
--reap
--enable_result_log
--disconnect con_clone

--connection default
--eval SET GLOBAL DEBUG = '-d,$ack_debug_point'
--force-rmdir $CLONE_DATADIR

--source include/restart_mysqld.inc

--replace_result $HOST HOST $PORT PORT
--eval SET GLOBAL clone_valid_donor_list = '$HOST:$PORT'
