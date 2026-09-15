-- 001_initial.sql
CREATE TABLE IF NOT EXISTS topics (
    thread_id INTEGER PRIMARY KEY,
    chat_id INTEGER NOT NULL,
    topic_name TEXT NOT NULL,
    workspace_path TEXT NOT NULL,
    conversation_id TEXT,
    model TEXT DEFAULT 'flash',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_topics_chat_id ON topics(chat_id);
