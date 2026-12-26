from __future__ import annotations

import math
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Optional


QOTD_PARTICIPATION_XP = 3
QOTD_CORRECT_XP = 5
QOTD_STREAK_XP = 20
QOTD_STREAK_LENGTH = 7

VALID_CHOICES = ("A", "B", "C", "D")


def local_now() -> datetime:
    """Return the current timezone-aware local datetime."""
    return datetime.now().astimezone()


def format_display_date(dt: datetime) -> str:
    """Format a datetime as a clean human-readable date string."""
    return f"{dt.strftime('%B')} {dt.day}, {dt.year}"


@dataclass(frozen=True)
class Question:
    """Represents a stored QOTD question for a specific server."""

    id: int
    guild_id: int
    question_number: int
    question_text: str
    choice_a: str
    choice_b: str
    choice_c: str
    choice_d: str
    correct_choice: str
    explanation: str
    image_path: Optional[str]
    image_filename: Optional[str]
    created_by: int
    created_at: str

    def choice_text(self, letter: str) -> str:
        """Return the choice text for A, B, C, or D."""
        mapping = {
            "A": self.choice_a,
            "B": self.choice_b,
            "C": self.choice_c,
            "D": self.choice_d,
        }
        return mapping[letter]


@dataclass(frozen=True)
class QotdPost:
    """Represents a posted Question of the Day instance."""

    id: int
    guild_id: int
    question_number: int
    previous_question_num: int
    channel_id: int
    message_id: Optional[int]
    posted_by: int
    posted_at: str
    question: Question


@dataclass(frozen=True)
class AnswerResult:
    """Result returned when a user clicks an answer choice on a QOTD."""

    already_answered: bool
    selected_choice: str
    correct_choice: str
    is_correct: bool
    explanation: str
    participation_xp: int
    correct_xp: int
    streak_bonus_xp: int
    xp_gained: int
    total_xp: int
    current_streak: int
    is_previous_qotd: bool = False


@dataclass(frozen=True)
class LeaderboardEntry:
    """A single user's rank and XP on the leaderboard."""

    rank: int
    user_id: int
    xp: int


@dataclass(frozen=True)
class LeaderboardSnapshot:
    """Top 10 leaderboard entries plus the requesting user's entry if outside top 10."""

    top_entries: list[LeaderboardEntry]
    requester_entry: Optional[LeaderboardEntry]


@dataclass(frozen=True)
class LeaderboardPage:
    """Paginated leaderboard slice plus requester rank summary."""

    entries: list[LeaderboardEntry]
    page: int
    total_pages: int
    total_users: int
    requester_entry: Optional[LeaderboardEntry]


class Database:
    """Persistent SQLite storage for per-server QOTD questions, responses, XP, and state."""

    def __init__(self, db_path: str | Path = "data/bot.db") -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=30.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute("PRAGMA journal_mode = WAL;")
        return conn

    def _init_schema(self) -> None:
        with closing(self._connect()) as conn:
            # If an older single-guild schema exists with empty tables, reset cleanly to multi-guild.
            existing_cols = [
                row["name"] for row in conn.execute("PRAGMA table_info(questions);").fetchall()
            ]
            if existing_cols and "guild_id" not in existing_cols:
                conn.executescript(
                    """
                    PRAGMA foreign_keys = OFF;
                    DROP TABLE IF EXISTS qotd_responses;
                    DROP TABLE IF EXISTS qotd_posts;
                    DROP TABLE IF EXISTS questions;
                    DROP TABLE IF EXISTS users;
                    DROP TABLE IF EXISTS bot_state;
                    PRAGMA foreign_keys = ON;
                    """
                )

            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS users (
                    guild_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    xp INTEGER NOT NULL DEFAULT 0,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (guild_id, user_id)
                );

                CREATE TABLE IF NOT EXISTS questions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    guild_id INTEGER NOT NULL,
                    question_number INTEGER NOT NULL,
                    question_text TEXT NOT NULL,
                    choice_a TEXT NOT NULL,
                    choice_b TEXT NOT NULL,
                    choice_c TEXT NOT NULL,
                    choice_d TEXT NOT NULL,
                    correct_choice TEXT NOT NULL CHECK(correct_choice IN ('A', 'B', 'C', 'D')),
                    explanation TEXT NOT NULL,
                    image_path TEXT,
                    image_filename TEXT,
                    created_by INTEGER NOT NULL,
                    created_at TEXT NOT NULL,
                    UNIQUE(guild_id, question_number)
                );

                CREATE TABLE IF NOT EXISTS qotd_posts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    guild_id INTEGER NOT NULL,
                    question_number INTEGER NOT NULL,
                    channel_id INTEGER NOT NULL,
                    message_id INTEGER,
                    posted_by INTEGER NOT NULL,
                    posted_at TEXT NOT NULL,
                    FOREIGN KEY (guild_id, question_number) REFERENCES questions(guild_id, question_number)
                );

                CREATE TABLE IF NOT EXISTS qotd_responses (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    qotd_id INTEGER NOT NULL,
                    guild_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    selected_choice TEXT NOT NULL CHECK(selected_choice IN ('A', 'B', 'C', 'D')),
                    is_correct INTEGER NOT NULL,
                    xp_awarded INTEGER NOT NULL,
                    streak_consumed INTEGER NOT NULL DEFAULT 0,
                    answered_at TEXT NOT NULL,
                    UNIQUE(qotd_id, user_id),
                    FOREIGN KEY (qotd_id) REFERENCES qotd_posts(id)
                );

                CREATE TABLE IF NOT EXISTS guild_state (
                    guild_id INTEGER PRIMARY KEY,
                    current_question_num INTEGER NOT NULL DEFAULT 0
                );
                """
            )

            # Migrate existing qotd_posts if it still enforces UNIQUE(guild_id, question_number).
            posts_sql_row = conn.execute(
                "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'qotd_posts';"
            ).fetchone()
            posts_sql = (posts_sql_row["sql"] or "") if posts_sql_row is not None else ""
            if "UNIQUE" in posts_sql.upper():
                conn.execute("PRAGMA foreign_keys = OFF;")
                conn.execute("BEGIN IMMEDIATE;")
                try:
                    conn.execute(
                        """
                        CREATE TABLE qotd_posts_new (
                            id INTEGER PRIMARY KEY AUTOINCREMENT,
                            guild_id INTEGER NOT NULL,
                            question_number INTEGER NOT NULL,
                            channel_id INTEGER NOT NULL,
                            message_id INTEGER,
                            posted_by INTEGER NOT NULL,
                            posted_at TEXT NOT NULL,
                            FOREIGN KEY (guild_id, question_number) REFERENCES questions(guild_id, question_number)
                        );
                        """
                    )
                    conn.execute(
                        """
                        INSERT INTO qotd_posts_new (
                            id, guild_id, question_number, channel_id, message_id, posted_by, posted_at
                        )
                        SELECT id, guild_id, question_number, channel_id, message_id, posted_by, posted_at
                        FROM qotd_posts;
                        """
                    )
                    conn.execute("DROP TABLE qotd_posts;")
                    conn.execute("ALTER TABLE qotd_posts_new RENAME TO qotd_posts;")
                    conn.execute("COMMIT;")
                except Exception:
                    if conn.in_transaction:
                        conn.execute("ROLLBACK;")
                    conn.execute("PRAGMA foreign_keys = ON;")
                    raise
                conn.execute("PRAGMA foreign_keys = ON;")

    @staticmethod
    def _row_to_question(row: sqlite3.Row) -> Question:
        return Question(
            id=int(row["id"]),
            guild_id=int(row["guild_id"]),
            question_number=int(row["question_number"]),
            question_text=str(row["question_text"]),
            choice_a=str(row["choice_a"]),
            choice_b=str(row["choice_b"]),
            choice_c=str(row["choice_c"]),
            choice_d=str(row["choice_d"]),
            correct_choice=str(row["correct_choice"]),
            explanation=str(row["explanation"]),
            image_path=row["image_path"],
            image_filename=row["image_filename"],
            created_by=int(row["created_by"]),
            created_at=str(row["created_at"]),
        )

    @staticmethod
    def _add_xp_in_tx(
        conn: sqlite3.Connection, guild_id: int, user_id: int, delta: int, timestamp: str
    ) -> int:
        row = conn.execute(
            "SELECT xp FROM users WHERE guild_id = ? AND user_id = ?;", (guild_id, user_id)
        ).fetchone()
        current_xp = int(row["xp"]) if row is not None else 0
        new_xp = max(0, current_xp + delta)
        conn.execute(
            """
            INSERT INTO users (guild_id, user_id, xp, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(guild_id, user_id) DO UPDATE SET
                xp = excluded.xp,
                updated_at = excluded.updated_at;
            """,
            (guild_id, user_id, new_xp, timestamp),
        )
        return new_xp

    def adjust_xp(
        self, guild_id: int, user_id: int, delta: int, now: Optional[datetime] = None
    ) -> tuple[int, int]:
        """Add or subtract XP for a user in a server (clamped at 0). Returns (previous_xp, new_xp)."""
        ts = (now or local_now()).isoformat()
        with closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE;")
            try:
                row = conn.execute(
                    "SELECT xp FROM users WHERE guild_id = ? AND user_id = ?;",
                    (guild_id, user_id),
                ).fetchone()
                prev_xp = int(row["xp"]) if row is not None else 0
                new_xp = self._add_xp_in_tx(conn, guild_id, user_id, delta, ts)
                conn.execute("COMMIT;")
                return prev_xp, new_xp
            except Exception:
                conn.execute("ROLLBACK;")
                raise

    def get_user_xp(self, guild_id: int, user_id: int) -> int:
        """Return a user's current XP in a server (0 if not yet in database)."""
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT xp FROM users WHERE guild_id = ? AND user_id = ?;",
                (guild_id, user_id),
            ).fetchone()
            return int(row["xp"]) if row is not None else 0

    def add_question(
        self,
        *,
        guild_id: int,
        question_text: str,
        choice_a: str,
        choice_b: str,
        choice_c: str,
        choice_d: str,
        correct_choice: str,
        explanation: str,
        created_by: int,
        image_path: Optional[str] = None,
        image_filename: Optional[str] = None,
        now: Optional[datetime] = None,
    ) -> Question:
        """Insert a new question for the given server with the next sequential question_number."""
        normalized_choice = correct_choice.strip().upper()
        if normalized_choice not in VALID_CHOICES:
            raise ValueError(f"Invalid correct_choice: {correct_choice!r}")

        ts = (now or local_now()).isoformat()
        with closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE;")
            try:
                row = conn.execute(
                    "SELECT COALESCE(MAX(question_number), 0) AS max_num FROM questions WHERE guild_id = ?;",
                    (guild_id,),
                ).fetchone()
                next_num = int(row["max_num"]) + 1
                cursor = conn.execute(
                    """
                    INSERT INTO questions (
                        guild_id, question_number, question_text,
                        choice_a, choice_b, choice_c, choice_d,
                        correct_choice, explanation,
                        image_path, image_filename,
                        created_by, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                    """,
                    (
                        guild_id,
                        next_num,
                        question_text,
                        choice_a,
                        choice_b,
                        choice_c,
                        choice_d,
                        normalized_choice,
                        explanation,
                        image_path,
                        image_filename,
                        created_by,
                        ts,
                    ),
                )
                created = conn.execute(
                    "SELECT * FROM questions WHERE id = ?;", (cursor.lastrowid,)
                ).fetchone()
                conn.execute("COMMIT;")
                assert created is not None
                return self._row_to_question(created)
            except Exception:
                conn.execute("ROLLBACK;")
                raise

    def get_question_by_number(self, guild_id: int, question_number: int) -> Optional[Question]:
        """Return a question by its server and question number, or None if not found."""
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT * FROM questions WHERE guild_id = ? AND question_number = ?;",
                (guild_id, question_number),
            ).fetchone()
            return self._row_to_question(row) if row is not None else None

    def delete_question(
        self, guild_id: int, question_number: int
    ) -> Optional[tuple[Question, int]]:
        """Delete a question by number, renumber later questions, and return (deleted, total)."""
        with closing(self._connect()) as conn:
            conn.execute("PRAGMA foreign_keys = OFF;")
            conn.execute("BEGIN IMMEDIATE;")
            try:
                q_row = conn.execute(
                    "SELECT * FROM questions WHERE guild_id = ? AND question_number = ?;",
                    (guild_id, question_number),
                ).fetchone()
                if q_row is None:
                    conn.execute("ROLLBACK;")
                    return None

                deleted = self._row_to_question(q_row)

                post_rows = conn.execute(
                    "SELECT id FROM qotd_posts WHERE guild_id = ? AND question_number = ?;",
                    (guild_id, question_number),
                ).fetchall()
                post_ids = [int(r["id"]) for r in post_rows]
                if post_ids:
                    placeholders = ",".join("?" for _ in post_ids)
                    conn.execute(
                        f"DELETE FROM qotd_responses WHERE qotd_id IN ({placeholders});",
                        post_ids,
                    )
                    conn.execute(
                        f"DELETE FROM qotd_posts WHERE id IN ({placeholders});",
                        post_ids,
                    )

                conn.execute(
                    "DELETE FROM questions WHERE guild_id = ? AND question_number = ?;",
                    (guild_id, question_number),
                )

                later_rows = conn.execute(
                    """
                    SELECT id, question_number
                    FROM questions
                    WHERE guild_id = ? AND question_number > ?
                    ORDER BY question_number ASC;
                    """,
                    (guild_id, question_number),
                ).fetchall()
                for row in later_rows:
                    conn.execute(
                        "UPDATE questions SET question_number = ? WHERE id = ?;",
                        (int(row["question_number"]) - 1, int(row["id"])),
                    )

                conn.execute(
                    """
                    UPDATE qotd_posts
                    SET question_number = question_number - 1
                    WHERE guild_id = ? AND question_number > ?;
                    """,
                    (guild_id, question_number),
                )

                state_row = conn.execute(
                    "SELECT current_question_num FROM guild_state WHERE guild_id = ?;",
                    (guild_id,),
                ).fetchone()
                if state_row is not None:
                    current_num = int(state_row["current_question_num"])
                    if current_num >= question_number:
                        conn.execute(
                            "UPDATE guild_state SET current_question_num = ? WHERE guild_id = ?;",
                            (max(0, current_num - 1), guild_id),
                        )

                total_row = conn.execute(
                    "SELECT COUNT(*) AS cnt FROM questions WHERE guild_id = ?;",
                    (guild_id,),
                ).fetchone()
                new_total = int(total_row["cnt"]) if total_row is not None else 0
                conn.execute("COMMIT;")
            except Exception:
                if conn.in_transaction:
                    conn.execute("ROLLBACK;")
                raise
            finally:
                conn.execute("PRAGMA foreign_keys = ON;")

        if deleted.image_path:
            Path(deleted.image_path).unlink(missing_ok=True)
        return deleted, new_total

    def get_question_status(self, guild_id: int) -> tuple[int, int]:
        """Return (current_question_num, total_questions) for a server."""
        with closing(self._connect()) as conn:
            state_row = conn.execute(
                "SELECT current_question_num FROM guild_state WHERE guild_id = ?;",
                (guild_id,),
            ).fetchone()
            current_num = int(state_row["current_question_num"]) if state_row is not None else 0
            total_row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM questions WHERE guild_id = ?;",
                (guild_id,),
            ).fetchone()
            total_questions = int(total_row["cnt"]) if total_row is not None else 0
            return current_num, total_questions

    def create_qotd(
        self,
        *,
        guild_id: int,
        channel_id: int,
        posted_by: int,
        target_question_number: Optional[int] = None,
        now: Optional[datetime] = None,
    ) -> tuple[Optional[QotdPost], Optional[str]]:
        """Create a qotd_posts record for the next unposted question or a specific question number.

        Returns (QotdPost, None) on success, or (None, error_message) if unavailable.
        """
        dt = now or local_now()
        ts = dt.isoformat()

        with closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE;")
            try:
                state_row = conn.execute(
                    "SELECT current_question_num FROM guild_state WHERE guild_id = ?;",
                    (guild_id,),
                ).fetchone()
                current_num = int(state_row["current_question_num"]) if state_row is not None else 0

                if target_question_number is not None:
                    q_row = conn.execute(
                        "SELECT * FROM questions WHERE guild_id = ? AND question_number = ?;",
                        (guild_id, target_question_number),
                    ).fetchone()
                    if q_row is None:
                        conn.execute("ROLLBACK;")
                        return None, f"Question #{target_question_number} was not found."

                    chosen_num = target_question_number
                else:
                    q_row = conn.execute(
                        """
                        SELECT q.*
                        FROM questions q
                        LEFT JOIN qotd_posts p
                          ON p.guild_id = q.guild_id AND p.question_number = q.question_number
                        WHERE q.guild_id = ? AND q.question_number > ? AND p.id IS NULL
                        ORDER BY q.question_number ASC
                        LIMIT 1;
                        """,
                        (guild_id, current_num),
                    ).fetchone()
                    if q_row is None:
                        conn.execute("ROLLBACK;")
                        return (
                            None,
                            "No more unposted questions available. Add a new question with /question first.",
                        )
                    chosen_num = int(q_row["question_number"])

                cursor = conn.execute(
                    """
                    INSERT INTO qotd_posts (
                        guild_id, question_number, channel_id, message_id, posted_by, posted_at
                    ) VALUES (?, ?, ?, NULL, ?, ?);
                    """,
                    (guild_id, chosen_num, channel_id, posted_by, ts),
                )
                qotd_id = int(cursor.lastrowid)
                new_current = max(current_num, chosen_num)
                conn.execute(
                    """
                    INSERT INTO guild_state (guild_id, current_question_num)
                    VALUES (?, ?)
                    ON CONFLICT(guild_id) DO UPDATE SET
                        current_question_num = excluded.current_question_num;
                    """,
                    (guild_id, new_current),
                )
                conn.execute("COMMIT;")
                question = self._row_to_question(q_row)
                return (
                    QotdPost(
                        id=qotd_id,
                        guild_id=guild_id,
                        question_number=chosen_num,
                        previous_question_num=current_num,
                        channel_id=channel_id,
                        message_id=None,
                        posted_by=posted_by,
                        posted_at=ts,
                        question=question,
                    ),
                    None,
                )
            except Exception:
                conn.execute("ROLLBACK;")
                raise

    def set_qotd_message_id(self, qotd_id: int, message_id: int) -> None:
        """Store the Discord message ID after sending a QOTD embed."""
        with closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE;")
            try:
                conn.execute(
                    "UPDATE qotd_posts SET message_id = ? WHERE id = ?;", (message_id, qotd_id)
                )
                conn.execute("COMMIT;")
            except Exception:
                conn.execute("ROLLBACK;")
                raise

    def delete_qotd_post_and_revert(self, qotd_id: int, previous_question_num: int) -> None:
        """Revert a QOTD post if sending the Discord message failed."""
        with closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE;")
            try:
                row = conn.execute(
                    "SELECT guild_id FROM qotd_posts WHERE id = ?;", (qotd_id,)
                ).fetchone()
                if row is not None:
                    guild_id = int(row["guild_id"])
                    conn.execute("DELETE FROM qotd_posts WHERE id = ?;", (qotd_id,))
                    conn.execute(
                        """
                        INSERT INTO guild_state (guild_id, current_question_num)
                        VALUES (?, ?)
                        ON CONFLICT(guild_id) DO UPDATE SET
                            current_question_num = excluded.current_question_num;
                        """,
                        (guild_id, previous_question_num),
                    )
                conn.execute("COMMIT;")
            except Exception:
                conn.execute("ROLLBACK;")
                raise

    def _apply_consecutive_streak_bonus_in_tx(
        self,
        conn: sqlite3.Connection,
        guild_id: int,
        user_id: int,
        answered_qotd_id: int,
        timestamp: str,
    ) -> tuple[int, int]:
        """Check for 7 consecutive unconsumed QOTD post answers containing answered_qotd_id."""
        rows = conn.execute(
            """
            WITH ordered_posts AS (
                SELECT id, ROW_NUMBER() OVER (ORDER BY id ASC) AS post_seq
                FROM qotd_posts
                WHERE guild_id = ?
            )
            SELECT r.id AS response_id, r.qotd_id, op.post_seq
            FROM qotd_responses r
            JOIN ordered_posts op ON op.id = r.qotd_id
            WHERE r.guild_id = ? AND r.user_id = ? AND r.streak_consumed = 0
            ORDER BY op.post_seq ASC;
            """,
            (guild_id, guild_id, user_id),
        ).fetchall()

        seq_to_response_id = {int(row["post_seq"]): int(row["response_id"]) for row in rows}
        answered_seq = next(
            (int(row["post_seq"]) for row in rows if int(row["qotd_id"]) == answered_qotd_id),
            None,
        )
        if answered_seq is None:
            return 0, 0

        left = answered_seq
        while (left - 1) in seq_to_response_id:
            left -= 1

        right = answered_seq
        while (right + 1) in seq_to_response_id:
            right += 1

        run_length = right - left + 1
        if run_length >= QOTD_STREAK_LENGTH:
            consumed_ids = [
                seq_to_response_id[seq] for seq in range(left, left + QOTD_STREAK_LENGTH)
            ]
            placeholders = ",".join("?" for _ in consumed_ids)
            conn.execute(
                f"UPDATE qotd_responses SET streak_consumed = 1 WHERE id IN ({placeholders});",
                consumed_ids,
            )
            self._add_xp_in_tx(conn, guild_id, user_id, QOTD_STREAK_XP, timestamp)
            remaining = run_length - QOTD_STREAK_LENGTH
            return QOTD_STREAK_XP, remaining

        return 0, run_length

    def record_qotd_answer(
        self,
        *,
        qotd_id: int,
        user_id: int,
        selected_choice: str,
        now: Optional[datetime] = None,
    ) -> Optional[AnswerResult]:
        """Record a user's answer for a QOTD, enforcing one attempt per user.

        Returns None if the QOTD post does not exist.
        """
        choice = selected_choice.strip().upper()
        if choice not in VALID_CHOICES:
            raise ValueError(f"Invalid choice: {selected_choice!r}")

        dt = now or local_now()
        ts = dt.isoformat()

        with closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE;")
            try:
                post_row = conn.execute(
                    """
                    SELECT p.id AS qotd_id, p.guild_id, p.question_number, q.correct_choice, q.explanation
                    FROM qotd_posts p
                    JOIN questions q
                      ON q.guild_id = p.guild_id AND q.question_number = p.question_number
                    WHERE p.id = ?;
                    """,
                    (qotd_id,),
                ).fetchone()
                if post_row is None:
                    conn.execute("ROLLBACK;")
                    return None

                guild_id = int(post_row["guild_id"])
                question_number = int(post_row["question_number"])
                correct_choice = str(post_row["correct_choice"])
                explanation = str(post_row["explanation"])

                existing = conn.execute(
                    """
                    SELECT selected_choice, is_correct
                    FROM qotd_responses
                    WHERE qotd_id = ? AND user_id = ?;
                    """,
                    (qotd_id, user_id),
                ).fetchone()
                if existing is not None:
                    user_row = conn.execute(
                        "SELECT xp FROM users WHERE guild_id = ? AND user_id = ?;",
                        (guild_id, user_id),
                    ).fetchone()
                    total_xp = int(user_row["xp"]) if user_row is not None else 0
                    conn.execute("COMMIT;")
                    return AnswerResult(
                        already_answered=True,
                        selected_choice=str(existing["selected_choice"]),
                        correct_choice=correct_choice,
                        is_correct=bool(existing["is_correct"]),
                        explanation=explanation,
                        participation_xp=0,
                        correct_xp=0,
                        streak_bonus_xp=0,
                        xp_gained=0,
                        total_xp=total_xp,
                        current_streak=0,
                    )

                is_correct = choice == correct_choice
                latest_row = conn.execute(
                    "SELECT id FROM qotd_posts WHERE guild_id = ? ORDER BY id DESC LIMIT 1;",
                    (guild_id,),
                ).fetchone()
                is_previous_qotd = latest_row is not None and int(latest_row["id"]) != qotd_id

                if is_previous_qotd:
                    conn.execute(
                        """
                        INSERT INTO qotd_responses (
                            qotd_id, guild_id, user_id, selected_choice, is_correct, xp_awarded, streak_consumed, answered_at
                        ) VALUES (?, ?, ?, ?, ?, 0, 1, ?);
                        """,
                        (qotd_id, guild_id, user_id, choice, int(is_correct), ts),
                    )
                    user_row = conn.execute(
                        "SELECT xp FROM users WHERE guild_id = ? AND user_id = ?;",
                        (guild_id, user_id),
                    ).fetchone()
                    total_xp = int(user_row["xp"]) if user_row is not None else 0
                    conn.execute("COMMIT;")
                    return AnswerResult(
                        already_answered=False,
                        selected_choice=choice,
                        correct_choice=correct_choice,
                        is_correct=is_correct,
                        explanation=explanation,
                        participation_xp=0,
                        correct_xp=0,
                        streak_bonus_xp=0,
                        xp_gained=0,
                        total_xp=total_xp,
                        current_streak=0,
                        is_previous_qotd=True,
                    )

                participation_xp = QOTD_PARTICIPATION_XP
                correct_xp = QOTD_CORRECT_XP if is_correct else 0
                base_xp = participation_xp + correct_xp

                conn.execute(
                    """
                    INSERT INTO qotd_responses (
                        qotd_id, guild_id, user_id, selected_choice, is_correct, xp_awarded, streak_consumed, answered_at
                    ) VALUES (?, ?, ?, ?, ?, ?, 0, ?);
                    """,
                    (qotd_id, guild_id, user_id, choice, int(is_correct), base_xp, ts),
                )
                total_xp = self._add_xp_in_tx(conn, guild_id, user_id, base_xp, ts)
                streak_bonus_xp, current_streak = self._apply_consecutive_streak_bonus_in_tx(
                    conn, guild_id, user_id, qotd_id, ts
                )
                total_xp += streak_bonus_xp

                conn.execute("COMMIT;")
                return AnswerResult(
                    already_answered=False,
                    selected_choice=choice,
                    correct_choice=correct_choice,
                    is_correct=is_correct,
                    explanation=explanation,
                    participation_xp=participation_xp,
                    correct_xp=correct_xp,
                    streak_bonus_xp=streak_bonus_xp,
                    xp_gained=base_xp + streak_bonus_xp,
                    total_xp=total_xp,
                    current_streak=current_streak,
                    is_previous_qotd=False,
                )
            except Exception:
                conn.execute("ROLLBACK;")
                raise

    def _get_ranked_entries(self, guild_id: int) -> list[LeaderboardEntry]:
        """Return all ranked users for a server ordered by XP descending."""
        with closing(self._connect()) as conn:
            rows = conn.execute(
                """
                SELECT user_id, xp
                FROM users
                WHERE guild_id = ?
                ORDER BY xp DESC, user_id ASC;
                """,
                (guild_id,),
            ).fetchall()

        return [
            LeaderboardEntry(rank=idx + 1, user_id=int(row["user_id"]), xp=int(row["xp"]))
            for idx, row in enumerate(rows)
        ]

    def get_user_rank(self, guild_id: int, user_id: int) -> tuple[int, int, int]:
        """Return (rank, xp, total_ranked_users) for a user in a server."""
        ranked = self._get_ranked_entries(guild_id)
        for entry in ranked:
            if entry.user_id == user_id:
                return entry.rank, entry.xp, len(ranked)
        return len(ranked) + 1, 0, len(ranked)

    def get_leaderboard_page(
        self, guild_id: int, requester_id: int, page: int = 1, page_size: int = 10
    ) -> LeaderboardPage:
        """Return one page of the server leaderboard plus requester entry if not on that page."""
        ranked = self._get_ranked_entries(guild_id)
        total_users = len(ranked)
        total_pages = max(1, math.ceil(total_users / page_size))
        clamped_page = max(1, min(page, total_pages))

        start = (clamped_page - 1) * page_size
        entries = ranked[start : start + page_size]
        in_page = any(entry.user_id == requester_id for entry in entries)

        if in_page or total_users == 0:
            requester_entry = None
        else:
            requester_entry = next(
                (entry for entry in ranked if entry.user_id == requester_id),
                LeaderboardEntry(rank=total_users + 1, user_id=requester_id, xp=0),
            )

        return LeaderboardPage(
            entries=entries,
            page=clamped_page,
            total_pages=total_pages,
            total_users=total_users,
            requester_entry=requester_entry,
        )

    def get_leaderboard(
        self, guild_id: int, requester_id: int, limit: int = 10
    ) -> LeaderboardSnapshot:
        """Return top `limit` users for a server and the requester's entry if outside top `limit`."""
        page_data = self.get_leaderboard_page(
            guild_id=guild_id, requester_id=requester_id, page=1, page_size=limit
        )
        return LeaderboardSnapshot(
            top_entries=page_data.entries, requester_entry=page_data.requester_entry
        )
