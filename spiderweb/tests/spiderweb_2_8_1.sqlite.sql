BEGIN TRANSACTION;
CREATE TABLE migration_records (
	id INTEGER NOT NULL,
	name VARCHAR(100) NOT NULL,
	PRIMARY KEY (id)
);
INSERT INTO "migration_records" VALUES(1,'existing app row');
CREATE TABLE spiderweb_permissions (
	id INTEGER NOT NULL,
	name VARCHAR(255) NOT NULL,
	codename VARCHAR(255) NOT NULL,
	PRIMARY KEY (id)
);
INSERT INTO "spiderweb_permissions" VALUES(3,'Read records','read_records');
CREATE TABLE spiderweb_sessions (
	id INTEGER NOT NULL,
	session_key VARCHAR(64) NOT NULL,
	csrf_token VARCHAR(64),
	user_id VARCHAR(64),
	session_data TEXT NOT NULL,
	created_at DATETIME NOT NULL,
	last_active DATETIME NOT NULL,
	ip_address VARCHAR(30) NOT NULL,
	user_agent TEXT NOT NULL,
	PRIMARY KEY (id)
);
INSERT INTO "spiderweb_sessions" VALUES(4,'legacy-session',NULL,'2','{"_auth_user_id": "2", "cart": ["example"]}','2026-01-01 00:00:00.000000','2026-01-01 00:00:00.000000','127.0.0.1','migration-test');
CREATE TABLE spiderweb_user_permissions (
	user_id INTEGER NOT NULL,
	permission_id INTEGER NOT NULL,
	PRIMARY KEY (user_id, permission_id),
	FOREIGN KEY(user_id) REFERENCES spiderweb_users (id),
	FOREIGN KEY(permission_id) REFERENCES spiderweb_permissions (id)
);
INSERT INTO "spiderweb_user_permissions" VALUES(2,3);
CREATE TABLE spiderweb_users (
	id INTEGER NOT NULL,
	password VARCHAR(128),
	last_login DATETIME,
	is_superuser BOOLEAN NOT NULL,
	username VARCHAR(150) NOT NULL,
	first_name VARCHAR(150) NOT NULL,
	last_name VARCHAR(150) NOT NULL,
	email VARCHAR(254) NOT NULL,
	is_staff BOOLEAN NOT NULL,
	is_active BOOLEAN NOT NULL,
	date_joined DATETIME NOT NULL,
	PRIMARY KEY (id)
);
INSERT INTO "spiderweb_users" VALUES(2,'',NULL,0,'legacy-user','','','',0,1,'2026-01-01 00:00:00.000000');
CREATE UNIQUE INDEX ix_spiderweb_permissions_codename ON spiderweb_permissions (codename);
CREATE UNIQUE INDEX ix_spiderweb_users_username ON spiderweb_users (username);
CREATE INDEX ix_spiderweb_sessions_session_key ON spiderweb_sessions (session_key);
COMMIT;
