# Skip the test unless component_mysqlbackup is available.
--disable_query_log
if (!$MYSQLBACKUP_COMPONENT) {
  --skip Test requires the mysqlbackup component (MYSQLBACKUP_COMPONENT)
}
--enable_query_log
