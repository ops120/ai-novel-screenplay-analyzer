-- 001: Initial schema creation
CREATE TABLE IF NOT EXISTS projects (
    id TEXT PRIMARY KEY,
    name TEXT,
    description TEXT NOT NULL DEFAULT ''
);
