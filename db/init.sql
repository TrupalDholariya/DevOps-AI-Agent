\getenv intake_password INTAKE_PASSWORD
CREATE ROLE intake LOGIN PASSWORD :'intake_password';
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
