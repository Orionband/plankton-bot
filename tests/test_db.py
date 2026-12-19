import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

import bot
from db import Database


class TestDatabaseAndBot(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "test.db"
        self.db = Database(self.db_path)

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def _seed_questions(self, count: int) -> None:
        for idx in range(1, count + 1):
            self.db.add_question(
                question_text=f"Question {idx}?",
                choice_a=f"A{idx}",
                choice_b=f"B{idx}",
                choice_c=f"C{idx}",
                choice_d=f"D{idx}",
                correct_choice="B",
                explanation=f"Because B{idx}.",
                created_by=845720492648300544,
            )

    def test_xp_add_remove_and_persistence(self) -> None:
        prev, new = self.db.adjust_xp(101, 15)
        self.assertEqual((prev, new), (0, 15))

        prev, new = self.db.adjust_xp(101, -5)
        self.assertEqual((prev, new), (15, 10))

        prev, new = self.db.adjust_xp(101, -50)
        self.assertEqual((prev, new), (10, 0))

        reopened = Database(self.db_path)
        self.assertEqual(reopened.get_user_xp(101), 0)

    def test_question_numbering_and_getquestion_does_not_count(self) -> None:
        self._seed_questions(2)
        self.assertEqual(self.db.get_question_status(), (0, 2))

        q1 = self.db.get_question_by_number(1)
        self.assertIsNotNone(q1)
        assert q1 is not None
        self.assertEqual(q1.question_text, "Question 1?")
        self.assertEqual(self.db.get_question_status(), (0, 2))

        post = self.db.create_next_qotd(channel_id=999, posted_by=845720492648300544)
        self.assertIsNotNone(post)
        assert post is not None
        self.assertEqual(post.question_number, 1)
        self.assertEqual(self.db.get_question_status(), (1, 2))

    def test_qotd_answering_lock_and_xp(self) -> None:
        self._seed_questions(2)
        post1 = self.db.create_next_qotd(channel_id=999, posted_by=845720492648300544)
        assert post1 is not None

        res_correct = self.db.record_qotd_answer(
            qotd_id=post1.id, user_id=2001, selected_choice="B"
        )
        assert res_correct is not None
        self.assertFalse(res_correct.already_answered)
        self.assertTrue(res_correct.is_correct)
        self.assertEqual(res_correct.xp_gained, 8)
        self.assertEqual(res_correct.total_xp, 8)

        # Second click by same user must be locked
        res_repeat = self.db.record_qotd_answer(
            qotd_id=post1.id, user_id=2001, selected_choice="A"
        )
        assert res_repeat is not None
        self.assertTrue(res_repeat.already_answered)
        self.assertEqual(res_repeat.selected_choice, "B")
        self.assertEqual(res_repeat.xp_gained, 0)
        self.assertEqual(res_repeat.total_xp, 8)

        # Another user can still answer and get incorrect (+3 XP)
        res_wrong = self.db.record_qotd_answer(
            qotd_id=post1.id, user_id=2002, selected_choice="A"
        )
        assert res_wrong is not None
        self.assertFalse(res_wrong.already_answered)
        self.assertFalse(res_wrong.is_correct)
        self.assertEqual(res_wrong.xp_gained, 3)
        self.assertEqual(res_wrong.total_xp, 3)

    def test_consecutive_seven_qotd_streak_bonus(self) -> None:
        self._seed_questions(15)
        posts = [
            self.db.create_next_qotd(channel_id=999, posted_by=845720492648300544)
            for _ in range(15)
        ]

        # User 3001 answers QOTDs 1..6 (no bonus yet)
        for post in posts[:6]:
            assert post is not None
            res = self.db.record_qotd_answer(qotd_id=post.id, user_id=3001, selected_choice="A")
            assert res is not None
            self.assertEqual(res.streak_bonus_xp, 0)

        # 7th consecutive QOTD awards +20 XP bonus
        assert posts[6] is not None
        res7 = self.db.record_qotd_answer(qotd_id=posts[6].id, user_id=3001, selected_choice="A")
        assert res7 is not None
        self.assertEqual(res7.streak_bonus_xp, 20)
        self.assertEqual(res7.xp_gained, 23)
        self.assertEqual(res7.total_xp, 7 * 3 + 20)

        # User 3002 answers 1..3, skips 4, answers 5..10 (only 6 consecutive: 5..10 -> no bonus)
        for idx in (0, 1, 2, 4, 5, 6, 7, 8, 9):
            p = posts[idx]
            assert p is not None
            res = self.db.record_qotd_answer(qotd_id=p.id, user_id=3002, selected_choice="A")
            assert res is not None
            self.assertEqual(res.streak_bonus_xp, 0)

        # Answering 11 makes 5..11 = 7 consecutive -> +20 XP bonus!
        assert posts[10] is not None
        res11 = self.db.record_qotd_answer(qotd_id=posts[10].id, user_id=3002, selected_choice="A")
        assert res11 is not None
        self.assertEqual(res11.streak_bonus_xp, 20)

    def test_leaderboard_top_10_and_outside_top_10(self) -> None:
        for uid in range(1, 13):
            self.db.adjust_xp(uid, uid * 10)

        # User 12 is rank 1 (in top 10)
        snap_top = self.db.get_leaderboard(requester_id=12, limit=10)
        self.assertEqual(len(snap_top.top_entries), 10)
        self.assertEqual(snap_top.top_entries[0].user_id, 12)
        self.assertIsNone(snap_top.requester_entry)

        # User 1 is rank 12 (outside top 10)
        snap_outside = self.db.get_leaderboard(requester_id=1, limit=10)
        self.assertEqual(len(snap_outside.top_entries), 10)
        self.assertIsNotNone(snap_outside.requester_entry)
        assert snap_outside.requester_entry is not None
        self.assertEqual(snap_outside.requester_entry.rank, 12)
        self.assertEqual(snap_outside.requester_entry.xp, 10)

    def test_admin_permission_helper(self) -> None:
        allowed_user = SimpleNamespace(
            guild_id=999,
            user=SimpleNamespace(id=bot.ALLOWED_USER_ID, roles=[]),
        )
        self.assertTrue(bot.has_admin_permission(allowed_user))  # type: ignore[arg-type]

        open_guild_user = SimpleNamespace(
            guild_id=bot.OPEN_ACCESS_GUILD_ID,
            user=SimpleNamespace(id=12345, roles=[]),
        )
        self.assertTrue(bot.has_admin_permission(open_guild_user))  # type: ignore[arg-type]

        denied_user = SimpleNamespace(
            guild_id=999,
            user=SimpleNamespace(id=12345, roles=[]),
        )
        self.assertFalse(bot.has_admin_permission(denied_user))  # type: ignore[arg-type]

    def test_qotd_embed_format(self) -> None:
        self._seed_questions(1)
        q = self.db.get_question_by_number(1)
        assert q is not None
        embed = bot._build_qotd_embed(1, "December 19, 2026", q)
        assert embed.description is not None
        self.assertTrue(embed.description.startswith("# QOTD #1\n> December 19, 2026\n\nQuestion 1?"))


if __name__ == "__main__":
    unittest.main()
