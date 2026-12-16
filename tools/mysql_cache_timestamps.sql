ALTER TABLE spiderweb_cache_entries
    MODIFY COLUMN expires_at DOUBLE NOT NULL,
    MODIFY COLUMN created_at DOUBLE NOT NULL,
    MODIFY COLUMN updated_at DOUBLE NOT NULL;
