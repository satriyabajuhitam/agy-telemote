-- 002_add_last_synced_step.sql
ALTER TABLE topics ADD COLUMN last_synced_step_index INTEGER DEFAULT 0;
