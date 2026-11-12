import fcntl
import os
from pathlib import Path
import shutil
from typing import Optional, Dict, List, Any, Union
from contextlib import asynccontextmanager, contextmanager
import aiosqlite
from . import config

@asynccontextmanager
async def get_db_connection(db_path: Optional[Path] = None):
    path = db_path or config.DB_PATH
    async with aiosqlite.connect(path) as conn:
        await conn.execute("PRAGMA journal_mode=WAL;")
        await conn.execute("PRAGMA busy_timeout=5000;")
        conn.row_factory = aiosqlite.Row
        yield conn


async def apply_migrations(db_path: Optional[Path] = None):
    async with get_db_connection(db_path) as conn:
        await conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations (version INTEGER PRIMARY KEY, applied_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)"
        )

        async with conn.execute("SELECT MAX(version) as v FROM schema_migrations") as cursor:
            row = await cursor.fetchone()
            current_version = row["v"] if row and row["v"] is not None else 0

        migrations_dir = config.BASE_DIR / "migrations"
        if migrations_dir.exists():
            files = sorted(migrations_dir.glob("*.sql"))
            for f in files:
                try:
                    version = int(f.name.split("_")[0])
                    if version > current_version:
                        config.logger.info("Applying migration %s", f.name)
                        sql = f.read_text(encoding="utf-8")
                        try:
                            await conn.executescript(sql)
                        except Exception as e:
                            # SQLite lacks ALTER TABLE ADD COLUMN IF NOT EXISTS; handle pre-existing columns idempotently.
                            if "duplicate column name" in str(e).lower():
                                config.logger.warning("Column already exists for migration %s: %s", f.name, e)
                            else:
                                raise
                        await conn.execute("INSERT INTO schema_migrations (version) VALUES (?)", (version,))
                        await conn.commit()
                except Exception as e:
                    config.logger.error("Failed to apply migration %s: %s", f.name, e)
                    raise

        # SQLite lacks ALTER TABLE ADD COLUMN IF NOT EXISTS; guarantee effort column across dynamic or legacy states.
        async with conn.execute("PRAGMA table_info(topics)") as cursor:
            columns = [r["name"] for r in await cursor.fetchall()]
        if columns and "effort" not in columns:
            await conn.execute("ALTER TABLE topics ADD COLUMN effort TEXT DEFAULT 'medium'")
            await conn.commit()


@contextmanager
def acquire_migration_lock(lock_path: Path):
    fd = None
    try:
        fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        if fd is not None:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)


def ensure_gateway_directory(project_dir: Path):
    gateway_dir = project_dir / ".gateway"
    uploads_dir = gateway_dir / "uploads"

    gateway_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
    uploads_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
    try:
        os.chmod(gateway_dir, 0o700)
        os.chmod(uploads_dir, 0o700)
    except OSError:
        pass

    gitignore_path = project_dir / ".gitignore"
    ignores = []
    if gitignore_path.exists():
        ignores = gitignore_path.read_text(encoding="utf-8").splitlines()

    changed = False
    if ".gateway/" not in ignores:
        ignores.append(".gateway/")
        changed = True
    if "uploads/" not in ignores:
        ignores.append("uploads/")
        changed = True

    if changed:
        gitignore_path.write_text("\n".join(ignores) + "\n", encoding="utf-8")

    lock_path = gateway_dir / ".migration.lock"
    with acquire_migration_lock(lock_path):
        legacy_uploads = project_dir / "uploads"
        if legacy_uploads.exists() and legacy_uploads.is_dir():
            for item in legacy_uploads.iterdir():
                dest = uploads_dir / item.name
                if not dest.exists():
                    shutil.move(str(item), str(dest))
            try:
                legacy_uploads.rmdir()
            except OSError:
                pass

        legacy_db = config.BASE_DIR / "gateway.db"
        new_db = gateway_dir / "state.db"
        if legacy_db.exists() and not new_db.exists():
            shutil.move(str(legacy_db), str(new_db))

async def init_db(db_path: Optional[Path] = None) -> None:
    ensure_gateway_directory(config.PROJECT_DIR)
    await apply_migrations(db_path)

def _format_topic_row(row: Union[aiosqlite.Row, Dict[str, Any]]) -> Dict[str, Any]:
    topic = dict(row)
    raw_effort = topic.get("effort")
    if isinstance(raw_effort, str):
        eff = raw_effort.strip().lower()
        topic["effort"] = eff if eff in ("low", "medium", "high") else "medium"
    else:
        topic["effort"] = "medium"
    topic["reasoning_effort"] = topic["effort"]
    return topic


async def get_topic(chat_id: int, thread_id: int, db_path: Optional[Path] = None) -> Optional[Dict[str, Any]]:
    async with get_db_connection(db_path) as conn:
        async with conn.execute(
            "SELECT * FROM topics WHERE chat_id = ? AND thread_id = ?",
            (chat_id, thread_id)
        ) as cursor:
            row = await cursor.fetchone()
            if row:
                return _format_topic_row(row)
            return None

async def save_topic(
    chat_id: int,
    thread_id: int,
    topic_name: str,
    workspace_path: Optional[Union[str, Path]] = None,
    conversation_id: Optional[str] = None,
    model: str = "flash",
    last_synced_step_index: Optional[int] = None,
    effort: Optional[str] = None,
    db_path: Optional[Path] = None,
    reasoning_effort: Optional[str] = None,
) -> None:
    if effort is None and reasoning_effort is not None:
        effort = reasoning_effort
    if workspace_path is not None:
        ws_str = str(workspace_path).strip()
        final_workspace = ws_str if (ws_str and ws_str != ".") else str(config.PROJECT_DIR)
    else:
        final_workspace = str(config.PROJECT_DIR)

    if final_workspace.endswith("/") and final_workspace != "/":
        final_workspace = final_workspace.rstrip("/")

    clean_effort: Optional[str] = None
    if effort is not None:
        if isinstance(effort, str):
            candidate = effort.strip().lower()
            clean_effort = candidate if candidate in ("low", "medium", "high") else "medium"
        else:
            clean_effort = "medium"

    async with get_db_connection(db_path) as conn:
        await conn.execute("""
            INSERT INTO topics (chat_id, thread_id, topic_name, workspace_path, conversation_id, model, last_synced_step_index, effort, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, COALESCE(?, 0), COALESCE(?, 'medium'), CURRENT_TIMESTAMP)
            ON CONFLICT(chat_id, thread_id) DO UPDATE SET
                topic_name = excluded.topic_name,
                workspace_path = excluded.workspace_path,
                conversation_id = excluded.conversation_id,
                model = excluded.model,
                last_synced_step_index = CASE
                    WHEN ? IS NOT NULL THEN ?
                    ELSE topics.last_synced_step_index
                END,
                effort = CASE
                    WHEN ? IS NOT NULL THEN ?
                    ELSE COALESCE(topics.effort, 'medium')
                END,
                updated_at = CURRENT_TIMESTAMP
        """, (chat_id, thread_id, topic_name, final_workspace, conversation_id, model, last_synced_step_index, clean_effort, last_synced_step_index, last_synced_step_index, clean_effort, clean_effort))
        await conn.commit()

async def update_last_synced_step(
    chat_id: int,
    thread_id: int,
    step_index: int,
    db_path: Optional[Path] = None,
) -> None:
    async with get_db_connection(db_path) as conn:
        await conn.execute("""
            UPDATE topics
            SET last_synced_step_index = ?, updated_at = CURRENT_TIMESTAMP
            WHERE chat_id = ? AND thread_id = ?
        """, (step_index, chat_id, thread_id))
        await conn.commit()

async def update_conversation_id(
    chat_id: int,
    thread_id: int,
    conversation_id: Optional[str],
    db_path: Optional[Path] = None,
) -> None:
    async with get_db_connection(db_path) as conn:
        await conn.execute("""
            UPDATE topics
            SET conversation_id = ?, updated_at = CURRENT_TIMESTAMP
            WHERE chat_id = ? AND thread_id = ?
        """, (conversation_id, chat_id, thread_id))
        await conn.commit()

async def update_topic_model(
    chat_id: int,
    thread_id: int,
    model: str,
    db_path: Optional[Path] = None,
) -> None:
    async with get_db_connection(db_path) as conn:
        await conn.execute("""
            UPDATE topics
            SET model = ?, updated_at = CURRENT_TIMESTAMP
            WHERE chat_id = ? AND thread_id = ?
        """, (model, chat_id, thread_id))
        await conn.commit()

async def update_topic_effort(
    chat_id: int,
    thread_id: int,
    effort: str,
    db_path: Optional[Path] = None,
) -> None:
    if isinstance(effort, str):
        candidate = effort.strip().lower()
        clean_effort = candidate if candidate in ("low", "medium", "high") else "medium"
    else:
        clean_effort = "medium"
    async with get_db_connection(db_path) as conn:
        await conn.execute("""
            UPDATE topics
            SET effort = ?, updated_at = CURRENT_TIMESTAMP
            WHERE chat_id = ? AND thread_id = ?
        """, (clean_effort, chat_id, thread_id))
        await conn.commit()

async def update_topic_name(
    chat_id: int,
    thread_id: int,
    topic_name: str,
    db_path: Optional[Path] = None,
) -> None:
    async with get_db_connection(db_path) as conn:
        await conn.execute("""
            UPDATE topics
            SET topic_name = ?, updated_at = CURRENT_TIMESTAMP
            WHERE chat_id = ? AND thread_id = ?
        """, (topic_name, chat_id, thread_id))
        await conn.commit()

async def update_workspace_path(
    chat_id: int,
    thread_id: int,
    workspace_path: str,
    db_path: Optional[Path] = None,
) -> None:
    async with get_db_connection(db_path) as conn:
        await conn.execute("""
            UPDATE topics
            SET workspace_path = ?, updated_at = CURRENT_TIMESTAMP
            WHERE chat_id = ? AND thread_id = ?
        """, (workspace_path, chat_id, thread_id))
        await conn.commit()

async def bind_topic_workspace(
    chat_id: int,
    thread_id: int,
    workspace_path: Union[str, Path],
    db_path: Optional[Path] = None,
) -> None:
    """
    Atomically bind a Topic to a workspace path.

    Updates workspace_path, resets conversation_id to None, and resets
    last_synced_step_index to 0. If the topic row already exists, preserves
    existing topic_name, model, and effort. If the topic row does not exist,
    inserts a new topic with canonical defaults.
    """
    ws_str = str(workspace_path).strip()
    final_workspace = ws_str if (ws_str and ws_str != ".") else str(config.PROJECT_DIR)
    if final_workspace.endswith("/") and final_workspace != "/":
        final_workspace = final_workspace.rstrip("/")

    default_topic_name = "General" if thread_id == 0 else f"Topic-{thread_id}"
    default_model = getattr(config, "DEFAULT_MODEL", "gemini-3.8-flash")
    default_effort = getattr(config, "DEFAULT_EFFORT", "medium")

    async with get_db_connection(db_path) as conn:
        await conn.execute("""
            INSERT INTO topics (chat_id, thread_id, topic_name, workspace_path, conversation_id, model, last_synced_step_index, effort, updated_at)
            VALUES (?, ?, ?, ?, NULL, ?, 0, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(chat_id, thread_id) DO UPDATE SET
                workspace_path = excluded.workspace_path,
                conversation_id = NULL,
                last_synced_step_index = 0,
                updated_at = CURRENT_TIMESTAMP
        """, (chat_id, thread_id, default_topic_name, final_workspace, default_model, default_effort))
        await conn.commit()

async def sync_all_topics_workspace(
    new_workspace_path: Optional[Union[str, Path]] = None,
    db_path: Optional[Path] = None,
    lock_single_project: Optional[bool] = None,
) -> None:
    if new_workspace_path is not None:
        raw_str = str(new_workspace_path).strip()
        target_path = raw_str if (raw_str and raw_str != ".") else str(config.PROJECT_DIR)
    else:
        target_path = str(config.PROJECT_DIR)

    if target_path.endswith("/") and target_path != "/":
        target_path = target_path.rstrip("/")

    lock = bool(getattr(config, "LOCK_SINGLE_PROJECT", False)) if lock_single_project is None else bool(lock_single_project)

    async with get_db_connection(db_path) as conn:
        if lock:
            await conn.execute("""
                UPDATE topics
                SET conversation_id = CASE
                        WHEN workspace_path IS NULL OR trim(workspace_path) = '' OR (CASE WHEN workspace_path = '/' THEN '/' ELSE rtrim(workspace_path, '/') END) != ? THEN NULL
                        ELSE conversation_id
                    END,
                    last_synced_step_index = CASE
                        WHEN workspace_path IS NULL OR trim(workspace_path) = '' OR (CASE WHEN workspace_path = '/' THEN '/' ELSE rtrim(workspace_path, '/') END) != ? THEN 0
                        ELSE last_synced_step_index
                    END,
                    workspace_path = ?,
                    updated_at = CURRENT_TIMESTAMP
                WHERE workspace_path IS NULL
                   OR trim(workspace_path) = ''
                   OR workspace_path != ?
            """, (target_path, target_path, target_path, target_path))
        else:
            await conn.execute("""
                UPDATE topics
                SET workspace_path = ?,
                    conversation_id = NULL,
                    last_synced_step_index = 0,
                    updated_at = CURRENT_TIMESTAMP
                WHERE workspace_path IS NULL OR trim(workspace_path) = ''
            """, (target_path,))
            await conn.execute("""
                UPDATE topics
                SET workspace_path = rtrim(workspace_path, '/'),
                    updated_at = CURRENT_TIMESTAMP
                WHERE workspace_path IS NOT NULL
                  AND length(workspace_path) > 1
                  AND workspace_path LIKE '%/'
            """)
        await conn.commit()

async def list_topics(chat_id: int, db_path: Optional[Path] = None) -> List[Dict[str, Any]]:
    async with get_db_connection(db_path) as conn:
        async with conn.execute(
            "SELECT * FROM topics WHERE chat_id = ? ORDER BY thread_id ASC",
            (chat_id,)
        ) as cursor:
            rows = await cursor.fetchall()
            return [_format_topic_row(r) for r in rows]

async def delete_topic(chat_id: int, thread_id: int, db_path: Optional[Path] = None) -> None:
    async with get_db_connection(db_path) as conn:
        await conn.execute("DELETE FROM topics WHERE chat_id = ? AND thread_id = ?", (chat_id, thread_id))
        await conn.commit()

async def get_registered_conversation_ids(db_path: Optional[Path] = None) -> set[str]:
    async with get_db_connection(db_path) as conn:
        async with conn.execute(
            "SELECT conversation_id FROM topics WHERE conversation_id IS NOT NULL AND conversation_id != ''"
        ) as cursor:
            rows = await cursor.fetchall()
            return {r["conversation_id"] for r in rows}

async def get_topic_by_conversation_id(conversation_id: str, db_path: Optional[Path] = None) -> Optional[Dict[str, Any]]:
    async with get_db_connection(db_path) as conn:
        async with conn.execute(
            "SELECT * FROM topics WHERE conversation_id = ? LIMIT 1",
            (conversation_id,)
        ) as cursor:
            row = await cursor.fetchone()
            if row:
                return _format_topic_row(row)
            return None

