\set ON_ERROR_STOP on

\getenv p1_admin_pw POSTGRES_PASSWORD
\getenv p1_dev_pw P1_DEV_DB_PASSWORD
\getenv p1_test_pw P1_TEST_DB_PASSWORD

SELECT length(:'p1_admin_pw') >= 16
   AND length(:'p1_dev_pw') >= 16
   AND length(:'p1_test_pw') >= 16
   AND :'p1_admin_pw' <> :'p1_dev_pw'
   AND :'p1_admin_pw' <> :'p1_test_pw'
   AND :'p1_dev_pw' <> :'p1_test_pw' AS p1_pw_policy_ok
\gset

\if :p1_pw_policy_ok
\else
  \echo 'ERROR: P1 database passwords must each be at least 16 characters and pairwise distinct.'
  SELECT 1 / 0 AS p1_password_policy_violation;
\endif

CREATE ROLE study_p1_dev
  WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS
  PASSWORD :'p1_dev_pw';

CREATE ROLE study_p1_test
  WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS
  PASSWORD :'p1_test_pw';

CREATE DATABASE study_p1_dev OWNER study_p1_dev;
CREATE DATABASE study_p1_test OWNER study_p1_test;

REVOKE CONNECT ON DATABASE study_p1_dev FROM PUBLIC;
REVOKE CONNECT ON DATABASE study_p1_test FROM PUBLIC;
REVOKE CONNECT ON DATABASE postgres FROM PUBLIC;
REVOKE CONNECT ON DATABASE template1 FROM PUBLIC;

GRANT CONNECT ON DATABASE study_p1_dev TO study_p1_dev;
GRANT CONNECT ON DATABASE study_p1_test TO study_p1_test;

\connect study_p1_dev
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT USAGE, CREATE ON SCHEMA public TO study_p1_dev;

\connect study_p1_test
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT USAGE, CREATE ON SCHEMA public TO study_p1_test;

\unset p1_admin_pw
\unset p1_dev_pw
\unset p1_test_pw
\unset p1_pw_policy_ok
