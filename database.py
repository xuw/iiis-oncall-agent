import aiosqlite
from contextlib import asynccontextmanager
from config import settings
from datetime import datetime
import json


async def init_db():
    """Initialize database schema"""
    async with aiosqlite.connect(settings.db_path) as db:
        await db.execute("PRAGMA journal_mode = WAL")
        await db.execute("PRAGMA busy_timeout = 5000")
        
        await db.execute("""
            CREATE TABLE IF NOT EXISTS tickets (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                category TEXT NOT NULL,
                title TEXT NOT NULL,
                description TEXT NOT NULL,
                user_email TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'open',
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                resolved_at DATETIME,
                email_sent INTEGER DEFAULT 0,
                result TEXT,
                duplicate_of INTEGER
            )
        """)
        
        await db.execute("""
            CREATE TABLE IF NOT EXISTS ticket_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ticket_id INTEGER NOT NULL,
                actor TEXT NOT NULL,
                type TEXT NOT NULL,
                content TEXT NOT NULL,
                metadata TEXT,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (ticket_id) REFERENCES tickets(id)
            )
        """)
        
        await db.execute("""
            CREATE INDEX IF NOT EXISTS idx_tickets_status 
            ON tickets(status)
        """)
        
        await db.execute("""
            CREATE INDEX IF NOT EXISTS idx_events_ticket 
            ON ticket_events(ticket_id)
        """)
        
        await db.commit()


@asynccontextmanager
async def get_db():
    """Get database connection"""
    async with aiosqlite.connect(settings.db_path) as db:
        db.row_factory = aiosqlite.Row
        yield db


async def create_ticket(category: str, title: str, description: str, user_email: str) -> int:
    """Create a new ticket"""
    async with get_db() as db:
        cursor = await db.execute(
            """INSERT INTO tickets (category, title, description, user_email, status)
               VALUES (?, ?, ?, ?, 'open')""",
            (category, title, description, user_email)
        )
        ticket_id = cursor.lastrowid
        
        await db.execute(
            """INSERT INTO ticket_events (ticket_id, actor, type, content)
               VALUES (?, 'user', 'created', ?)""",
            (ticket_id, f"Category: {category}\n\n{description}")
        )
        
        await db.commit()
        return ticket_id


async def get_ticket(ticket_id: int) -> dict | None:
    """Get ticket by ID"""
    async with get_db() as db:
        cursor = await db.execute(
            "SELECT * FROM tickets WHERE id = ?", (ticket_id,)
        )
        row = await cursor.fetchone()
        return dict(row) if row else None


async def get_tickets(status: str | None = None, limit: int = 100, offset: int = 0) -> list[dict]:
    """Get tickets with optional status filter"""
    async with get_db() as db:
        if status:
            query = "SELECT * FROM tickets WHERE status = ? ORDER BY created_at DESC LIMIT ? OFFSET ?"
            cursor = await db.execute(query, (status, limit, offset))
        else:
            query = "SELECT * FROM tickets ORDER BY created_at DESC LIMIT ? OFFSET ?"
            cursor = await db.execute(query, (limit, offset))
        
        rows = await cursor.fetchall()
        return [dict(row) for row in rows]


async def update_ticket_status(ticket_id: int, status: str, result: str | None = None):
    """Update ticket status"""
    async with get_db() as db:
        resolved_at = datetime.now() if status in ('resolved', 'escalated') else None
        await db.execute(
            """UPDATE tickets 
               SET status = ?, updated_at = CURRENT_TIMESTAMP, resolved_at = ?, result = ?
               WHERE id = ?""",
            (status, resolved_at, result, ticket_id)
        )
        await db.commit()


async def add_event(ticket_id: int, actor: str, event_type: str, content: str, metadata: dict | None = None):
    """Add an event to ticket"""
    async with get_db() as db:
        await db.execute(
            """INSERT INTO ticket_events (ticket_id, actor, type, content, metadata)
               VALUES (?, ?, ?, ?, ?)""",
            (ticket_id, actor, event_type, content, json.dumps(metadata) if metadata else None)
        )
        await db.commit()


async def get_events(ticket_id: int) -> list[dict]:
    """Get all events for a ticket"""
    async with get_db() as db:
        cursor = await db.execute(
            """SELECT * FROM ticket_events 
               WHERE ticket_id = ? 
               ORDER BY created_at ASC""",
            (ticket_id,)
        )
        rows = await cursor.fetchall()
        events = []
        for row in rows:
            event = dict(row)
            if event['metadata']:
                event['metadata'] = json.loads(event['metadata'])
            events.append(event)
        return events



async def ensure_duplicate_of_column():
    """Add duplicate_of column if missing (migration)"""
    async with get_db() as conn:
        cursor = await conn.execute("PRAGMA table_info(tickets)")
        cols = [row['name'] for row in await cursor.fetchall()]
        if 'duplicate_of' not in cols:
            await conn.execute("ALTER TABLE tickets ADD COLUMN duplicate_of INTEGER")
            await conn.commit()


async def find_recent_candidates(category: str, minutes: int = 10) -> list[dict]:
    """Find recent non-duplicate tickets in the same category"""
    async with get_db() as conn:
        cursor = await conn.execute(
            """SELECT * FROM tickets 
               WHERE category = ? 
               AND status != 'duplicate'
               AND created_at >= datetime('now', ?)
               ORDER BY created_at DESC
               LIMIT 10""",
            (category, f'-{minutes} minutes')
        )
        rows = await cursor.fetchall()
        return [dict(row) for row in rows]


async def find_recent_candidates_all(minutes: int = 10) -> list[dict]:
    """#12: Find recent non-duplicate tickets across ALL categories.
    Same-category tickets are ordered first so LLM can weight them higher,
    but cross-category duplicates (e.g. 'litellm down' vs 'claude timeout')
    are also surfaced so the LLM can decide.
    """
    # #16: SQLite connection pooling note:
    # aiosqlite opens a new connection per context manager call.
    # For SQLite, this is acceptable — WAL mode allows concurrent reads and
    # a single writer, so per-request connections are fine and safe.
    # Full connection pooling (e.g. SQLAlchemy pool) is not needed for SQLite.
    async with get_db() as conn:
        cursor = await conn.execute(
            """SELECT * FROM tickets 
               WHERE status != 'duplicate'
               AND created_at >= datetime('now', ?)
               ORDER BY created_at DESC
               LIMIT 20""",
            (f'-{minutes} minutes',)
        )
        rows = await cursor.fetchall()
        return [dict(row) for row in rows]


async def mark_duplicate(ticket_id: int, original_id: int):
    """Mark a ticket as duplicate of another"""
    async with get_db() as conn:
        await conn.execute(
            """UPDATE tickets 
               SET status = 'duplicate', duplicate_of = ?, updated_at = CURRENT_TIMESTAMP,
                   result = ?
               WHERE id = ?""",
            (original_id, f'此工单与 #{original_id} 重复，请查看该工单的处理结果。', ticket_id)
        )
        await conn.commit()


async def get_queue_position(ticket_id: int) -> dict:
    """Get queue position for a ticket"""
    async with get_db() as conn:
        # Count open tickets created before this one
        cursor = await conn.execute(
            """SELECT COUNT(*) as ahead FROM tickets 
               WHERE status = 'open' AND id < ?""",
            (ticket_id,)
        )
        ahead = (await cursor.fetchone())['ahead']
        
        # Count total in queue
        cursor = await conn.execute(
            "SELECT COUNT(*) as total FROM tickets WHERE status = 'open'"
        )
        total = (await cursor.fetchone())['total']
        
        # Check if currently being processed
        cursor = await conn.execute(
            "SELECT status FROM tickets WHERE id = ?", (ticket_id,)
        )
        row = await cursor.fetchone()
        status = row['status'] if row else 'unknown'
        
        return {
            "position": ahead + 1 if status == 'open' else 0,
            "total_in_queue": total,
            "status": status
        }


async def get_user_tickets(user_email: str, limit: int = 50, offset: int = 0) -> list[dict]:
    """Get tickets for a specific user"""
    async with get_db() as conn:
        cursor = await conn.execute(
            """SELECT * FROM tickets WHERE user_email = ? 
               ORDER BY created_at DESC LIMIT ? OFFSET ?""",
            (user_email, limit, offset)
        )
        rows = await cursor.fetchall()
        return [dict(row) for row in rows]


async def get_stats() -> dict:
    """Get admin statistics"""
    async with get_db() as db:
        # Total tickets
        cursor = await db.execute("SELECT COUNT(*) as count FROM tickets")
        total = (await cursor.fetchone())['count']
        
        # By status
        cursor = await db.execute(
            "SELECT COUNT(*) as count FROM tickets WHERE status = 'resolved'"
        )
        resolved = (await cursor.fetchone())['count']
        
        cursor = await db.execute(
            "SELECT COUNT(*) as count FROM tickets WHERE status = 'escalated'"
        )
        escalated = (await cursor.fetchone())['count']
        
        # Avg resolution time
        cursor = await db.execute("""
            SELECT AVG((julianday(resolved_at) - julianday(created_at)) * 24 * 60) as avg_minutes
            FROM tickets 
            WHERE resolved_at IS NOT NULL
        """)
        avg_time = (await cursor.fetchone())['avg_minutes']
        
        # By category
        cursor = await db.execute(
            "SELECT category, COUNT(*) as count FROM tickets GROUP BY category"
        )
        categories = {row['category']: row['count'] for row in await cursor.fetchall()}
        
        return {
            "total_tickets": total,
            "resolved_count": resolved,
            "escalated_count": escalated,
            "avg_resolution_time_minutes": avg_time,
            "categories": categories
        }
