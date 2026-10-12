-- Migration 003: Recreate topics table with composite primary key (chat_id, thread_id)
BEGIN TRANSACTION;

DROP TABLE IF EXISTS topics_new;

CREATE TABLE IF NOT EXISTS topics_new (
    chat_id INTEGER NOT NULL,
    thread_id INTEGER NOT NULL,
    topic_name TEXT NOT NULL,
    workspace_path TEXT NOT NULL,
    conversation_id TEXT,
    model TEXT DEFAULT 'flash',
    last_synced_step_index INTEGER DEFAULT 0,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (chat_id, thread_id)
);

INSERT OR REPLACE INTO topics_new (
    chat_id, thread_id, topic_name, workspace_path, conversation_id, model, last_synced_step_index, created_at, updated_at
)
SELECT 
    chat_id,
    thread_id,
    COALESCE(topic_name, 'General'),
    COALESCE(workspace_path, ''),
    conversation_id,
    COALESCE(model, 'flash'),
    COALESCE(last_synced_step_index, 0),
    COALESCE(created_at, CURRENT_TIMESTAMP),
    COALESCE(updated_at, CURRENT_TIMESTAMP)
FROM topics;

DROP TABLE topics;
ALTER TABLE topics_new RENAME TO topics;
CREATE INDEX IF NOT EXISTS idx_topics_chat_id ON topics(chat_id);

COMMIT;
