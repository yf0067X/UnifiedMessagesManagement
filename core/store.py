"""SQLite 持久化。

设计上只做三件事：存消息、去重、记状态流转。
换 MySQL 时，把这里的 SQL 换成对应驱动即可，上层服务代码不用动。
"""

import json
import os
import sqlite3
import threading
import time
from contextlib import contextmanager

import config
from core import state_machine
from core.schema import now_iso

_lock = threading.Lock()


@contextmanager
def get_conn():
    """每次操作开一个新连接，避免多线程共用连接出问题。"""
    os.makedirs(os.path.dirname(config.DB_PATH), exist_ok=True)
    conn = sqlite3.connect(config.DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init_db() -> None:
    with get_conn() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS messages (
                id              TEXT PRIMARY KEY,
                platform        TEXT NOT NULL,
                event_id        TEXT NOT NULL,          -- 和 platform 一起做幂等键
                conversation_id TEXT NOT NULL,
                conversation_name TEXT,
                sender_id       TEXT NOT NULL,
                sender_name     TEXT NOT NULL,
                msg_type        TEXT NOT NULL,
                content         TEXT NOT NULL,          -- JSON
                reply_to        TEXT,
                reply_context   TEXT,                   -- JSON：回复时原路返回用的凭证
                status          TEXT NOT NULL,
                version         INTEGER NOT NULL DEFAULT 1,   -- 乐观锁版本号
                created_at      TEXT NOT NULL,
                updated_at      TEXT NOT NULL,
                -- 幂等键必须带平台：飞书的事件 ID 和钉钉的 msgId 各自独立编号，
                -- 只按 event_id 唯一会让两个平台撞号，真实消息被当成重复丢掉
                UNIQUE (platform, event_id)
            );

            CREATE TABLE IF NOT EXISTS traces (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                message_id  TEXT NOT NULL,
                status      TEXT NOT NULL,
                at          TEXT NOT NULL,
                note        TEXT
            );

            -- 跨平台待办。msg_type=todo 的消息进来时自动生成一条，
            -- 也可以由演示接口直接造一条不挂在消息上的待办。
            CREATE TABLE IF NOT EXISTS todos (
                id          TEXT PRIMARY KEY,
                message_id  TEXT,
                platform    TEXT NOT NULL,
                event_id    TEXT NOT NULL,          -- 和 platform 一起做幂等键
                title       TEXT NOT NULL,
                detail      TEXT,
                owner       TEXT,
                due_at      TEXT,
                state       TEXT NOT NULL DEFAULT 'open',   -- open / done
                created_at  TEXT NOT NULL,
                updated_at  TEXT NOT NULL,
                UNIQUE (platform, event_id)
            );

            CREATE INDEX IF NOT EXISTS idx_messages_created ON messages(created_at DESC);
            CREATE INDEX IF NOT EXISTS idx_messages_platform ON messages(platform);
            CREATE INDEX IF NOT EXISTS idx_traces_message ON traces(message_id);
            CREATE INDEX IF NOT EXISTS idx_todos_state ON todos(state, due_at);
            """
        )
        _migrate_to_platform_unique(conn)
        _ensure_reply_context_column(conn)


def _ensure_reply_context_column(conn) -> None:
    """给老库补 reply_context 列。

    这一列是后加的（给「回复原路返回」存凭证用），已经跑起来的实例里
    表结构不会自己变。SQLite 的 ADD COLUMN 只加空列、不重建表、不动已有数据，
    重复执行也安全。
    """
    columns = {row["name"] for row in conn.execute("PRAGMA table_info(messages)")}
    if "reply_context" not in columns:
        conn.execute("ALTER TABLE messages ADD COLUMN reply_context TEXT")


def _is_legacy_unique(conn, table: str) -> bool:
    """判断老库的表是不是「event_id 单列唯一」。

    直接读 sqlite_master 里的建表语句：老版本建表时写的是
    `event_id TEXT NOT NULL UNIQUE`，新版本收紧成表级 UNIQUE(platform, event_id)。
    去掉空白后比对，避免缩进和换行影响判断。
    """
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)
    ).fetchone()
    if not row or not row["sql"]:
        return False
    compact = "".join(row["sql"].split()).upper()
    return "UNIQUE(PLATFORM,EVENT_ID)" not in compact and "EVENT_IDTEXTNOTNULLUNIQUE" in compact


def _migrate_to_platform_unique(conn) -> None:
    """把老库的「event_id 唯一」升级成「platform + event_id 唯一」。

    SQLite 不能直接改约束，只能建新表搬数据：改名 -> 建新表 -> INSERT SELECT -> 删旧表。
    顺序执行，任何一步报错都会抛出，不会被静默吞掉；迁移前建议先备份 umm.db。
    """
    legacy = [t for t in ("messages", "todos") if _is_legacy_unique(conn, t)]
    if not legacy:
        return

    if "messages" in legacy:
        conn.executescript(
            """
            ALTER TABLE messages RENAME TO messages_v1;
            CREATE TABLE messages (
                id              TEXT PRIMARY KEY,
                platform        TEXT NOT NULL,
                event_id        TEXT NOT NULL,
                conversation_id TEXT NOT NULL,
                conversation_name TEXT,
                sender_id       TEXT NOT NULL,
                sender_name     TEXT NOT NULL,
                msg_type        TEXT NOT NULL,
                content         TEXT NOT NULL,
                reply_to        TEXT,
                reply_context   TEXT,
                status          TEXT NOT NULL,
                version         INTEGER NOT NULL DEFAULT 1,
                created_at      TEXT NOT NULL,
                updated_at      TEXT NOT NULL,
                UNIQUE (platform, event_id)
            );
            INSERT INTO messages (
                id, platform, event_id, conversation_id, conversation_name,
                sender_id, sender_name, msg_type, content, reply_to,
                status, version, created_at, updated_at
            )
            SELECT
                id, platform, event_id, conversation_id, conversation_name,
                sender_id, sender_name, msg_type, content, reply_to,
                status, version, created_at, updated_at
            FROM messages_v1;
            DROP TABLE messages_v1;
            """
        )

    if "todos" in legacy:
        conn.executescript(
            """
            ALTER TABLE todos RENAME TO todos_v1;
            CREATE TABLE todos (
                id          TEXT PRIMARY KEY,
                message_id  TEXT,
                platform    TEXT NOT NULL,
                event_id    TEXT NOT NULL,
                title       TEXT NOT NULL,
                detail      TEXT,
                owner       TEXT,
                due_at      TEXT,
                state       TEXT NOT NULL DEFAULT 'open',
                created_at  TEXT NOT NULL,
                updated_at  TEXT NOT NULL,
                UNIQUE (platform, event_id)
            );
            INSERT INTO todos (
                id, message_id, platform, event_id, title, detail,
                owner, due_at, state, created_at, updated_at
            )
            SELECT
                id, message_id, platform, event_id, title, detail,
                owner, due_at, state, created_at, updated_at
            FROM todos_v1;
            DROP TABLE todos_v1;
            """
        )

    # 改表名会带走旧索引，搬完数据要按新表重建
    conn.executescript(
        """
        CREATE INDEX IF NOT EXISTS idx_messages_created ON messages(created_at DESC);
        CREATE INDEX IF NOT EXISTS idx_messages_platform ON messages(platform);
        CREATE INDEX IF NOT EXISTS idx_traces_message ON traces(message_id);
        CREATE INDEX IF NOT EXISTS idx_todos_state ON todos(state, due_at);
        """
    )


def _row_to_message(row) -> dict:
    # 老库可能还没这一列（迁移之前读到的行），取不到就当没有凭证
    try:
        reply_context = json.loads(row["reply_context"]) if row["reply_context"] else {}
    except (IndexError, KeyError, json.JSONDecodeError):
        reply_context = {}

    return {
        "id": row["id"],
        "platform": row["platform"],
        "event_id": row["event_id"],
        "conversation": {"id": row["conversation_id"], "name": row["conversation_name"]},
        "sender": {"id": row["sender_id"], "name": row["sender_name"]},
        "msg_type": row["msg_type"],
        "content": json.loads(row["content"]),
        "reply_to": row["reply_to"],
        "reply_context": reply_context,
        "status": row["status"],
        "version": row["version"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def insert_message(message: dict) -> bool:
    """写入一条消息。返回 True 表示新插入，False 表示已存在（被幂等去重）。

    event_id 上有 UNIQUE 约束，重复投递会直接命中 IntegrityError，这里转成返回值。
    """
    with _lock, get_conn() as conn:
        try:
            conn.execute(
                """
                INSERT INTO messages (
                    id, platform, event_id, conversation_id, conversation_name,
                    sender_id, sender_name, msg_type, content, reply_to,
                    reply_context, status, version, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    message["id"],
                    message["platform"],
                    message["event_id"],
                    message["conversation"]["id"],
                    message["conversation"].get("name", ""),
                    message["sender"]["id"],
                    message["sender"]["name"],
                    message["msg_type"],
                    json.dumps(message["content"], ensure_ascii=False),
                    message.get("reply_to"),
                    json.dumps(message.get("reply_context") or {}, ensure_ascii=False),
                    message["status"],
                    1,
                    message["created_at"],
                    message["updated_at"],
                ),
            )
        except sqlite3.IntegrityError:
            return False

        conn.execute(
            "INSERT INTO traces (message_id, status, at, note) VALUES (?, ?, ?, ?)",
            (message["id"], message["status"], now_iso(), "平台事件到达，验签通过"),
        )
        return True


def get_message(message_id: str) -> dict | None:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM messages WHERE id = ?", (message_id,)).fetchone()
        return _row_to_message(row) if row else None


def list_messages(platform: str | None = None, status: str | None = None, limit: int = 60) -> list[dict]:
    sql = "SELECT * FROM messages WHERE 1=1"
    args: list = []
    if platform:
        sql += " AND platform = ?"
        args.append(platform)
    if status:
        sql += " AND status = ?"
        args.append(status)
    sql += " ORDER BY created_at DESC, rowid DESC LIMIT ?"
    args.append(limit)

    with get_conn() as conn:
        rows = conn.execute(sql, args).fetchall()
        return [_row_to_message(r) for r in rows]


def transition(message_id: str, target: str, note: str = "", expected_version: int | None = None) -> dict:
    """推进消息状态。

    两层保护：
    1. 状态机校验：不允许的状态跳跃直接抛异常；
    2. 乐观锁：传入 expected_version 时，版本对不上就说明有人先改了，抛异常。
    """
    with _lock, get_conn() as conn:
        row = conn.execute("SELECT status, version FROM messages WHERE id = ?", (message_id,)).fetchone()
        if not row:
            raise KeyError(f"消息 {message_id} 不存在")

        current = row["status"]
        state_machine.check(current, target)

        if expected_version is not None and row["version"] != expected_version:
            raise RuntimeError("消息已被其他操作修改，请刷新后重试")

        # 带上版本号做条件更新：多进程部署时线程锁管不到另一个进程，
        # 靠这条 CAS 语句保证只有一个请求能把状态改成功。
        updated = conn.execute(
            "UPDATE messages SET status = ?, version = version + 1, updated_at = ? "
            "WHERE id = ? AND version = ?",
            (target, now_iso(), message_id, row["version"]),
        )
        if updated.rowcount == 0:
            raise RuntimeError("消息状态刚被其他请求改过，请刷新后重试")
        conn.execute(
            "INSERT INTO traces (message_id, status, at, note) VALUES (?, ?, ?, ?)",
            (message_id, target, now_iso(), note),
        )

    return get_message(message_id)


def log_duplicate(event_id: str) -> bool:
    """重复投递被丢弃时留一条记录，挂在已存在的那条消息上。

    不写这条的话，stats 里的「已拦截重复」永远是 0，指标就成了摆设。
    """
    with _lock, get_conn() as conn:
        row = conn.execute("SELECT id FROM messages WHERE event_id = ?", (event_id,)).fetchone()
        if not row:
            return False
        conn.execute(
            "INSERT INTO traces (message_id, status, at, note) VALUES (?, ?, ?, ?)",
            (row["id"], "duplicate", now_iso(), "重复事件，已丢弃"),
        )
        return True


def log_note(message_id: str, tag: str, note: str) -> bool:
    """记一条不影响状态的流水，比如发送重试。

    和 transition 的区别：这里不动 messages.status，只往 traces 追加一行。
    重试信息以前只走 SSE，页面一刷新就丢了；落库之后「第几次、为什么失败」还能翻出来。
    """
    with _lock, get_conn() as conn:
        row = conn.execute("SELECT id FROM messages WHERE id = ?", (message_id,)).fetchone()
        if not row:
            return False
        conn.execute(
            "INSERT INTO traces (message_id, status, at, note) VALUES (?, ?, ?, ?)",
            (message_id, tag, now_iso(), note),
        )
        return True


def get_traces(message_id: str) -> list[dict]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT status, at, note FROM traces WHERE message_id = ? ORDER BY id",
            (message_id,),
        ).fetchall()
        return [{"status": r["status"], "at": r["at"], "note": r["note"]} for r in rows]


def stats() -> dict:
    """给首页仪表盘用的计数。"""
    with get_conn() as conn:
        rows = conn.execute("SELECT status, COUNT(*) AS n FROM messages GROUP BY status").fetchall()
        by_status = {r["status"]: r["n"] for r in rows}

        platform_rows = conn.execute("SELECT platform, COUNT(*) AS n FROM messages GROUP BY platform").fetchall()
        by_platform = {r["platform"]: r["n"] for r in platform_rows}

        total = conn.execute("SELECT COUNT(*) AS n FROM messages").fetchone()["n"]
        duplicated = conn.execute(
            "SELECT COUNT(*) AS n FROM traces WHERE status = 'duplicate'"
        ).fetchone()["n"]

    return {
        "total": total,
        "by_status": by_status,
        "by_platform": by_platform,
        "rejected_duplicates": duplicated,
    }


def backup_database(keep: int = 10) -> str | None:
    """把当前库文件拷一份到 data/backups/，返回相对路径。

    为什么要有：真实平台发进来的消息（比如企业微信回调）删掉就永久没了，
    而「清空重来」是演示时最容易误按的按钮。这里用 SQLite 自带的 backup API
    而不是直接拷贝文件，避免 WAL 里还没落盘的数据被漏掉。
    """
    if not os.path.exists(config.DB_PATH):
        return None
    backup_dir = os.path.join(os.path.dirname(config.DB_PATH), "backups")
    os.makedirs(backup_dir, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    target = os.path.join(backup_dir, f"umm-{stamp}.db")
    with _lock:
        src = sqlite3.connect(config.DB_PATH, timeout=15)
        try:
            dst = sqlite3.connect(target)
            try:
                src.backup(dst)
            finally:
                dst.close()
        finally:
            src.close()
    # 只留最近 keep 份，别把磁盘堆满
    olds = sorted(
        (f for f in os.listdir(backup_dir) if f.startswith("umm-") and f.endswith(".db")),
        reverse=True,
    )
    for name in olds[keep:]:
        try:
            os.remove(os.path.join(backup_dir, name))
        except OSError:
            pass
    return os.path.relpath(target, os.path.dirname(config.DB_PATH))


def reset_demo_data() -> None:
    """清空演示数据，演示前点一下就有干净的初始状态。

    注意：调用方应先用 backup_database() 留一份快照，这里不做备份。
    """
    with _lock, get_conn() as conn:
        conn.execute("DELETE FROM messages")
        conn.execute("DELETE FROM traces")
        conn.execute("DELETE FROM todos")


# ------------------------------------------------------------------ 待办

def _row_to_todo(row) -> dict:
    return {
        "id": row["id"],
        "message_id": row["message_id"],
        "platform": row["platform"],
        "event_id": row["event_id"],
        "title": row["title"],
        "detail": row["detail"],
        "owner": row["owner"],
        "due_at": row["due_at"],
        "state": row["state"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def upsert_todo(message: dict) -> bool:
    """把一条 msg_type=todo 的消息收进待办清单。

    event_id 上同样有 UNIQUE 约束：同一条待办消息重复投递时，
    消息层先被去重拦掉，这里再加一层，保证清单里不会出现两条一样的。
    返回 True 表示确实新增了一条。
    """
    content = message.get("content", {})
    title = (content.get("title") or "").strip()
    if not title:
        return False

    with _lock, get_conn() as conn:
        cur = conn.execute(
            """
            INSERT OR IGNORE INTO todos (
                id, message_id, platform, event_id, title, detail,
                owner, due_at, state, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'open', ?, ?)
            """,
            (
                message["id"],
                message["id"],
                message["platform"],
                message["event_id"],
                title,
                content.get("detail", ""),
                content.get("owner", ""),
                content.get("due_at", ""),
                message["created_at"],
                message["updated_at"],
            ),
        )
        return cur.rowcount > 0


def list_todos(platform: str | None = None, state: str | None = None, limit: int = 100) -> list[dict]:
    """按平台、状态筛待办。排序规则：没做完的在前，同组按截止时间近的在前。"""
    sql = "SELECT * FROM todos WHERE 1=1"
    args: list = []
    if platform:
        sql += " AND platform = ?"
        args.append(platform)
    if state:
        sql += " AND state = ?"
        args.append(state)
    sql += " ORDER BY CASE state WHEN 'open' THEN 0 ELSE 1 END, COALESCE(due_at, '9999'), created_at DESC LIMIT ?"
    args.append(limit)

    with get_conn() as conn:
        rows = conn.execute(sql, args).fetchall()
        return [_row_to_todo(r) for r in rows]


def get_todo(todo_id: str) -> dict | None:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM todos WHERE id = ?", (todo_id,)).fetchone()
        return _row_to_todo(row) if row else None


def complete_todo(todo_id: str) -> dict:
    """勾掉一条待办。重复勾选不报错，返回当前状态就行。"""
    with _lock, get_conn() as conn:
        row = conn.execute("SELECT id, message_id, state FROM todos WHERE id = ?", (todo_id,)).fetchone()
        if not row:
            raise KeyError(f"待办 {todo_id} 不存在")
        if row["state"] != "done":
            conn.execute(
                "UPDATE todos SET state = 'done', updated_at = ? WHERE id = ?",
                (now_iso(), todo_id),
            )
            if row["message_id"]:
                conn.execute(
                    "INSERT INTO traces (message_id, status, at, note) VALUES (?, ?, ?, ?)",
                    (row["message_id"], "todo_done", now_iso(), "待办已在统一入口勾选完成"),
                )
    return get_todo(todo_id)


def todo_stats() -> dict:
    """待办面板的计数：未完成按平台分开，加上总数。"""
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT platform, state, COUNT(*) AS n FROM todos GROUP BY platform, state"
        ).fetchall()

    by_platform: dict[str, int] = {}
    open_total = 0
    done_total = 0
    for row in rows:
        if row["state"] == "open":
            by_platform[row["platform"]] = by_platform.get(row["platform"], 0) + row["n"]
            open_total += row["n"]
        else:
            done_total += row["n"]
    return {"open": open_total, "done": done_total, "open_by_platform": by_platform}
