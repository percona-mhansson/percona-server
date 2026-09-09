# Three-factor account. Factors 2 and 3 are cleartext_plugin_server: it does
# not store the password inside the server (AUTH_FLAG_USES_INTERNAL_STORAGE),
# so authentication_policy accepts it there. A login that stops at factor 2
# still succeeds if the client rejects factor 3 (bound
# >= MAX_AUTHENTICATION_FACTOR - 2). Factor 3 is what pins the bound at
# >= MAX_AUTHENTICATION_FACTOR - 1.

SET @saved_authentication_policy = @@global.authentication_policy;
SET GLOBAL authentication_policy = 'caching_sha2_password,cleartext_plugin_server,cleartext_plugin_server';

CREATE USER mfa39832236@localhost
  IDENTIFIED WITH caching_sha2_password BY 'factor1'
  AND IDENTIFIED WITH cleartext_plugin_server BY 'factor2'
  AND IDENTIFIED WITH cleartext_plugin_server BY 'factor3';
