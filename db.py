from __future__ import annotations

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
    """Represents a stored QOTD question."""

    id: int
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
    question_number: int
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


class Database:
    """Persistent SQLite storage for QOTD questions, responses, XP, and bot state."""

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
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS users (
                    user_id INTEGER PRIMARY KEY,
                    xp INTEGER NOT NULL DEFAULT 0,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS questions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    question_number INTEGER NOT NULL UNIQUE,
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
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS qotd_posts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    question_number INTEGER NOT NULL UNIQUE,
                    channel_id INTEGER NOT NULL,
                    message_id INTEGER,
                    posted_by INTEGER NOT NULL,
                    posted_at TEXT NOT NULL,
                    FOREIGN KEY (question_number) REFERENCES questions(question_number)
                );

                CREATE TABLE IF NOT EXISTS qotd_responses (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    qotd_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    selected_choice TEXT NOT NULL CHECK(selected_choice IN ('A', 'B', 'C', 'D')),
                    is_correct INTEGER NOT NULL,
                    xp_awarded INTEGER NOT NULL,
                    streak_consumed INTEGER NOT NULL DEFAULT 0,
                    answered_at TEXT NOT NULL,
                    UNIQUE(qotd_id, user_id),
                    FOREIGN KEY (qotd_id) REFERENCES qotd_posts(id)
                );

                CREATE TABLE IF NOT EXISTS bot_state (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                """
            )
            conn.execute("BEGIN IMMEDIATE;")
            try:
                conn.execute(
                    "INSERT OR IGNORE INTO bot_state (key, value) VALUES ('current_question_num', '0');"
                )
                conn.execute("COMMIT;")
            except Exception:
                conn.execute("ROLLBACK;")
                raise

    @staticmethod
    def _row_to_question(row: sqlite3.Row) -> Question:
        return Question(
            id=int(row["id"]),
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
    def _add_xp_in_tx(conn: sqlite3.Connection, user_id: int, delta: int, timestamp: str) -> int:
        row = conn.execute("SELECT xp FROM users WHERE user_id = ?;", (user_id,)).fetchone()
        current_xp = int(row["xp"]) if row is not None else 0
        new_xp = max(0, current_xp + delta)
        conn.execute(
            """
            INSERT INTO users (user_id, xp, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET xp = excluded.xp, updated_at = excluded.updated_at;
            """,
            (user_id, new_xp, timestamp),
        )
        return new_xp

    def adjust_xp(self, user_id: int, delta: int, now: Optional[datetime] = None) -> tuple[int, int]:
        """Add or subtract XP for a user (clamped at 0). Returns (previous_xp, new_xp)."""
        ts = (now or local_now()).isoformat()
        with closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE;")
            try:
                row = conn.execute("SELECT xp FROM users WHERE user_id = ?;", (user_id,)).fetchone()
                prev_xp = int(row["xp"]) if row is not None else 0
                new_xp = self._add_xp_in_tx(conn, user_id, delta, ts)
                conn.execute("COMMIT;")
                return prev_xp, new_xp
            except Exception:
                conn.execute("ROLLBACK;")
                raise

    def get_user_xp(self, user_id: int) -> int:
        """Return a user's current XP (0 if not yet in database)."""
        with closing(self._connect()) as conn:
            row = conn.execute("SELECT xp FROM users WHERE user_id = ?;", (user_id,)).fetchone()
            return int(row["xp"]) if row is not None else 0

    def add_question(
        self,
        *,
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
        """Insert a new question with the next sequential question_number."""
        normalized_choice = correct_choice.strip().upper()
        if normalized_choice not in VALID_CHOICES:
            raise ValueError(f"Invalid correct_choice: {correct_choice!r}")

        ts = (now or local_now()).isoformat()
        with closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE;")
            try:
                row = conn.execute(
                    "SELECT COALESCE(MAX(question_number), 0) AS max_num FROM questions;"
                ).fetchone()
                next_num = int(row["max_num"]) + 1
                cursor = conn.execute(
                    """
                    INSERT INTO questions (
                        question_number, question_text,
                        choice_a, choice_b, choice_c, choice_d,
                        correct_choice, explanation,
                        image_path, image_filename,
                        created_by, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                    """,
                    (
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

    def get_question_by_number(self, question_number: int) -> Optional[Question]:
        """Return a question by its sequential question number, or None if not found."""
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT * FROM questions WHERE question_number = ?;", (question_number,)
            ).fetchone()
            return self._row_to_question(row) if row is not None else None

    def get_question_status(self) -> tuple[int, int]:
        """Return (current_question_num, total_questions)."""
        with closing(self._connect()) as conn:
            state_row = conn.execute(
                "SELECT value FROM bot_state WHERE key = 'current_question_num';"
            ).fetchone()
            current_num = int(state_row["value"]) if state_row is not None else 0
            total_row = conn.execute("SELECT COUNT(*) AS cnt FROM questions;").fetchone()
            total_questions = int(total_row["cnt"]) if total_row is not None else 0
            return current_num, total_questions

    def create_next_qotd(
        self,
        *,
        channel_id: int,
        posted_by: int,
        now: Optional[datetime] = None,
    ) -> Optional[QotdPost]:
        """Advance current_question_num and create a qotd_posts record for the next question.

        Returns None if there is no next question available.
        """
        dt = now or local_now()
        ts = dt.isoformat()

        with closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE;")
            try:
                state_row = conn.execute(
                    "SELECT value FROM bot_state WHERE key = 'current_question_num';"
                ).fetchone()
                current_num = int(state_row["value"]) if state_row is not None else 0
                next_num = current_num + 1

                q_row = conn.execute(
                    "SELECT * FROM questions WHERE question_number = ?;", (next_num,)
                ).fetchone()
                if q_row is None:
                    conn.execute("ROLLBACK;")
                    return None

                cursor = conn.execute(
                    """
                    INSERT INTO qotd_posts (
                        question_number, channel_id, message_id, posted_by, posted_at
                    ) VALUES (?, ?, NULL, ?, ?);
                    """,
                    (next_num, channel_id, posted_by, ts),
                )
                qotd_id = int(cursor.lastrowid)
                conn.execute(
                    """
                    INSERT INTO bot_state (key, value) VALUES ('current_question_num', ?)
                    ON CONFLICT(key) DO UPDATE SET value = excluded.value;
                    """,
                    (str(next_num),),
                )
                conn.execute("COMMIT;")
                question = self._row_to_question(q_row)
                return QotdPost(
                    id=qotd_id,
                    question_number=next_num,
                    channel_id=channel_id,
                    message_id=None,
                    posted_by=posted_by,
                    posted_at=ts,
                    question=question,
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

    def delete_qotd_post_and_revert(self, qotd_id: int) -> None:
        """Revert a QOTD post if sending the Discord message failed."""
        with closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE;")
            try:
                row = conn.execute(
                    "SELECT question_number FROM qotd_posts WHERE id = ?;", (qotd_id,)
                ).fetchone()
                if row is not None:
                    q_num = int(row["question_number"])
                    conn.execute("DELETE FROM qotd_posts WHERE id = ?;", (qotd_id,))
                    conn.execute(
                        """
                        UPDATE bot_state SET value = ?
                        WHERE key = 'current_question_num' AND CAST(value AS INTEGER) = ?;
                        """,
                        (str(max(0, q_num - 1)), q_num),
                    )
                conn.execute("COMMIT;")
            except Exception:
                conn.execute("ROLLBACK;")
                raise

    def _apply_consecutive_streak_bonus_in_tx(
        self,
        conn: sqlite3.Connection,
        user_id: int,
        answered_q_num: int,
        timestamp: str,
    ) -> tuple[int, int]:
        """Check for 7 consecutive unconsumed QOTD answers containing answered_q_num.

        Returns (streak_bonus_xp, current_unconsumed_streak_length).
        """
        rows = conn.execute(
            """
            SELECT r.id AS response_id, p.question_number
            FROM qotd_responses r
            JOIN qotd_posts p ON p.id = r.qotd_id
            WHERE r.user_id = ? AND r.streak_consumed = 0
            ORDER BY p.question_number ASC;
            """,
            (user_id,),
        ).fetchall()

        num_to_response_id = {int(row["question_number"]): int(row["response_id"]) for row in rows}
        if answered_q_num not in num_to_response_id:
            return 0, 0

        left = answered_q_num
        while (left - 1) in num_to_response_id:
            left -= 1

        right = answered_q_num
        while (right + 1) in num_to_response_id:
            right += 1

        run_length = right - left + 1
        if run_length >= QOTD_STREAK_LENGTH:
            consumed_ids = [
                num_to_response_id[q_num] for q_num in range(left, left + QOTD_STREAK_LENGTH)
            ]
            placeholders = ",".join("?" for _ in consumed_ids)
            conn.execute(
                f"UPDATE qotd_responses SET streak_consumed = 1 WHERE id IN ({placeholders});",
                consumed_ids,
            )
            self._add_xp_in_tx(conn, user_id, QOTD_STREAK_XP, timestamp)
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
                    SELECT p.id AS qotd_id, p.question_number, q.correct_choice, q.explanation
                    FROM qotd_posts p
                    JOIN questions q ON q.question_number = p.question_number
                    WHERE p.id = ?;
                    """,
                    (qotd_id,),
                ).fetchone()
                if post_row is None:
                    conn.execute("ROLLBACK;")
                    return None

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
                        "SELECT xp FROM users WHERE user_id = ?;", (user_id,)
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
                participation_xp = QOTD_PARTICIPATION_XP
                correct_xp = QOTD_CORRECT_XP if is_correct else 0
                base_xp = participation_xp + correct_xp

                conn.execute(
                    """
                    INSERT INTO qotd_responses (
                        qotd_id, user_id, selected_choice, is_correct, xp_awarded, streak_consumed, answered_at
                    ) VALUES (?, ?, ?, ?, ?, 0, ?);
                    """,
                    (qotd_id, user_id, choice, int(is_correct), base_xp, ts),
                )
                total_xp = self._add_xp_in_tx(conn, user_id, base_xp, ts)
                streak_bonus_xp, current_streak = self._apply_consecutive_streak_bonus_in_tx(
                    conn, user_id, question_number, ts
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
                )
            except Exception:
                conn.execute("ROLLBACK;")
                raise

    def get_leaderboard(self, requester_id: int, limit: int = 10) -> LeaderboardSnapshot:
        """Return top `limit` users and the requester's entry if not inside the top list."""
        with closing(self._connect()) as conn:
            rows = conn.execute(
                """
                SELECT user_id, xp
                FROM users
                ORDER BY xp DESC, user_id ASC;
                """
            ).fetchall()

        ranked = [
            LeaderboardEntry(rank=idx + 1, user_id=int(row["user_id"]), xp=int(row["xp"]))
            for idx, row in enumerate(rows)
        ]
        top_entries = ranked[:limit]
        in_top = any(entry.user_id == requester_id for entry in top_entries)

        if in_top:
            requester_entry = None
        else:
            requester_entry = next(
                (entry for entry in ranked if entry.user_id == requester_id),
                LeaderboardEntry(rank=len(ranked) + 1, user_id=requester_id, xp=0),
            )

        return LeaderboardSnapshot(top_entries=top_entries, requester_entry=requester_entry)
