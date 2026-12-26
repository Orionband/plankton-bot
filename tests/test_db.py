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
        self.guild_a = 111111
        self.guild_b = 222222

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def _seed_questions(self, guild_id: int, count: int) -> None:
        for idx in range(1, count + 1):
            self.db.add_question(
                guild_id=guild_id,
                question_text=f"Guild {guild_id} Question {idx}?",
                choice_a=f"A{idx}",
                choice_b=f"B{idx}",
                choice_c=f"C{idx}",
                choice_d=f"D{idx}",
                correct_choice="B",
                explanation=f"Because B{idx}.",
                created_by=845720492648300544,
            )

    def test_xp_add_remove_and_persistence_per_guild(self) -> None:
        prev, new = self.db.adjust_xp(self.guild_a, 101, 15)
        self.assertEqual((prev, new), (0, 15))

        # Other guild remains isolated
        self.assertEqual(self.db.get_user_xp(self.guild_b, 101), 0)

        prev, new = self.db.adjust_xp(self.guild_a, 101, -5)
        self.assertEqual((prev, new), (15, 10))

        prev, new = self.db.adjust_xp(self.guild_a, 101, -50)
        self.assertEqual((prev, new), (10, 0))

        reopened = Database(self.db_path)
        self.assertEqual(reopened.get_user_xp(self.guild_a, 101), 0)

    def test_question_isolation_and_getquestion_does_not_count(self) -> None:
        self._seed_questions(self.guild_a, 2)
        self._seed_questions(self.guild_b, 1)
        self.assertEqual(self.db.get_question_status(self.guild_a), (0, 2))
        self.assertEqual(self.db.get_question_status(self.guild_b), (0, 1))

        q1 = self.db.get_question_by_number(self.guild_a, 1)
        assert q1 is not None
        self.assertEqual(q1.question_text, f"Guild {self.guild_a} Question 1?")
        self.assertEqual(self.db.get_question_status(self.guild_a), (0, 2))

        post, err = self.db.create_qotd(
            guild_id=self.guild_a, channel_id=999, posted_by=845720492648300544
        )
        self.assertIsNone(err)
        assert post is not None
        self.assertEqual(post.question_number, 1)
        self.assertEqual(self.db.get_question_status(self.guild_a), (1, 2))
        self.assertEqual(self.db.get_question_status(self.guild_b), (0, 1))

    def test_qotd_skip_to_question_number_and_revert(self) -> None:
        self._seed_questions(self.guild_a, 5)

        # Skip straight to question 3
        post3, err = self.db.create_qotd(
            guild_id=self.guild_a,
            channel_id=999,
            posted_by=845720492648300544,
            target_question_number=3,
        )
        self.assertIsNone(err)
        assert post3 is not None
        self.assertEqual(post3.question_number, 3)
        self.assertEqual(self.db.get_question_status(self.guild_a), (3, 5))

        # Re-posting question 3 is allowed and creates a distinct QOTD post
        repost3, repost_err = self.db.create_qotd(
            guild_id=self.guild_a,
            channel_id=999,
            posted_by=845720492648300544,
            target_question_number=3,
        )
        self.assertIsNone(repost_err)
        assert repost3 is not None
        self.assertNotEqual(repost3.id, post3.id)
        self.assertEqual(repost3.question_number, 3)

        # Next automatic /qotd posts question 4
        post4, err4 = self.db.create_qotd(
            guild_id=self.guild_a,
            channel_id=999,
            posted_by=845720492648300544,
        )
        self.assertIsNone(err4)
        assert post4 is not None
        self.assertEqual(post4.question_number, 4)

        # Revert post4 restores previous_question_num = 3
        self.db.delete_qotd_post_and_revert(post4.id, post4.previous_question_num)
        self.assertEqual(self.db.get_question_status(self.guild_a), (3, 5))

        # Skipping back to unposted question 2 works too
        post2, err2 = self.db.create_qotd(
            guild_id=self.guild_a,
            channel_id=999,
            posted_by=845720492648300544,
            target_question_number=2,
        )
        self.assertIsNone(err2)
        assert post2 is not None
        self.assertEqual(post2.question_number, 2)
        self.assertEqual(self.db.get_question_status(self.guild_a), (3, 5))

    def test_qotd_answering_lock_and_xp(self) -> None:
        self._seed_questions(self.guild_a, 2)
        post1, _ = self.db.create_qotd(
            guild_id=self.guild_a, channel_id=999, posted_by=845720492648300544
        )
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
        self.assertFalse(res_wrong.is_previous_qotd)
        self.assertEqual(res_wrong.xp_gained, 3)
        self.assertEqual(res_wrong.total_xp, 3)

        # Post QOTD #2 so QOTD #1 becomes a previous QOTD
        post2, _ = self.db.create_qotd(
            guild_id=self.guild_a, channel_id=999, posted_by=845720492648300544
        )
        assert post2 is not None

        # User 2003 can still answer previous QOTD #1, gets feedback, but 0 XP
        res_prev = self.db.record_qotd_answer(
            qotd_id=post1.id, user_id=2003, selected_choice="B"
        )
        assert res_prev is not None
        self.assertFalse(res_prev.already_answered)
        self.assertTrue(res_prev.is_previous_qotd)
        self.assertTrue(res_prev.is_correct)
        self.assertEqual(res_prev.xp_gained, 0)
        self.assertEqual(res_prev.total_xp, 0)
        self.assertEqual(self.db.get_user_xp(self.guild_a, 2003), 0)

        # User 2003 still cannot answer QOTD #1 twice
        res_prev_repeat = self.db.record_qotd_answer(
            qotd_id=post1.id, user_id=2003, selected_choice="A"
        )
        assert res_prev_repeat is not None
        self.assertTrue(res_prev_repeat.already_answered)

    def test_consecutive_seven_qotd_streak_bonus(self) -> None:
        self._seed_questions(self.guild_a, 12)
        posts = []

        # Post and answer QOTDs 1..6 sequentially (no bonus yet)
        for idx in range(6):
            post, _ = self.db.create_qotd(
                guild_id=self.guild_a, channel_id=999, posted_by=845720492648300544
            )
            assert post is not None
            posts.append(post)

            res = self.db.record_qotd_answer(qotd_id=post.id, user_id=3001, selected_choice="A")
            assert res is not None
            self.assertEqual(res.streak_bonus_xp, 0)

            # User 3002 answers 1..3, skips 4, answers 5..6
            if idx != 3:
                res2 = self.db.record_qotd_answer(
                    qotd_id=post.id, user_id=3002, selected_choice="A"
                )
                assert res2 is not None
                self.assertEqual(res2.streak_bonus_xp, 0)

        # 7th consecutive QOTD awards +20 XP bonus to user 3001 (not user 3002 who missed #4)
        post7, _ = self.db.create_qotd(
            guild_id=self.guild_a, channel_id=999, posted_by=845720492648300544
        )
        assert post7 is not None
        posts.append(post7)

        res7_u1 = self.db.record_qotd_answer(qotd_id=post7.id, user_id=3001, selected_choice="A")
        assert res7_u1 is not None
        self.assertEqual(res7_u1.streak_bonus_xp, 20)
        self.assertEqual(res7_u1.xp_gained, 23)
        self.assertEqual(res7_u1.total_xp, 7 * 3 + 20)

        res7_u2 = self.db.record_qotd_answer(qotd_id=post7.id, user_id=3002, selected_choice="A")
        assert res7_u2 is not None
        self.assertEqual(res7_u2.streak_bonus_xp, 0)

        # User 3002 answering missed #4 late gives 0 XP and does not bridge 1..3 with 5..7
        late4 = self.db.record_qotd_answer(qotd_id=posts[3].id, user_id=3002, selected_choice="A")
        assert late4 is not None
        self.assertTrue(late4.is_previous_qotd)
        self.assertEqual(late4.xp_gained, 0)

        # QOTDs 8..10 give user 3002 streak 4..6 (no bonus yet), then 11 gives 7 consecutive -> +20 XP
        for idx in range(7, 11):
            post, _ = self.db.create_qotd(
                guild_id=self.guild_a, channel_id=999, posted_by=845720492648300544
            )
            assert post is not None
            res2 = self.db.record_qotd_answer(qotd_id=post.id, user_id=3002, selected_choice="A")
            assert res2 is not None
            if idx < 10:
                self.assertEqual(res2.streak_bonus_xp, 0)
            else:
                self.assertEqual(res2.streak_bonus_xp, 20)

    def test_leaderboard_top_10_and_outside_top_10_per_guild(self) -> None:
        for uid in range(1, 13):
            self.db.adjust_xp(self.guild_a, uid, uid * 10)
        self.db.adjust_xp(self.guild_b, 999, 500)

        # User 12 is rank 1 (in top 10) in guild_a
        snap_top = self.db.get_leaderboard(guild_id=self.guild_a, requester_id=12, limit=10)
        self.assertEqual(len(snap_top.top_entries), 10)
        self.assertEqual(snap_top.top_entries[0].user_id, 12)
        self.assertIsNone(snap_top.requester_entry)

        # User 1 is rank 12 (outside top 10) in guild_a
        snap_outside = self.db.get_leaderboard(guild_id=self.guild_a, requester_id=1, limit=10)
        self.assertEqual(len(snap_outside.top_entries), 10)
        self.assertIsNotNone(snap_outside.requester_entry)
        assert snap_outside.requester_entry is not None
        self.assertEqual(snap_outside.requester_entry.rank, 12)
        self.assertEqual(snap_outside.requester_entry.xp, 10)

        # Guild B is separate
        snap_b = self.db.get_leaderboard(guild_id=self.guild_b, requester_id=999, limit=10)
        self.assertEqual(len(snap_b.top_entries), 1)
        self.assertEqual(snap_b.top_entries[0].user_id, 999)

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

    def test_qotd_embed_format_without_and_with_image(self) -> None:
        self._seed_questions(self.guild_a, 1)
        q_no_img = self.db.get_question_by_number(self.guild_a, 1)
        assert q_no_img is not None
        embeds_no_img = bot._build_qotd_embeds(1, "December 19, 2026", q_no_img)
        self.assertEqual(len(embeds_no_img), 1)
        assert embeds_no_img[0].description is not None
        self.assertTrue(
            embeds_no_img[0].description.startswith(
                f"# QOTD #1\n> December 19, 2026\n\nGuild {self.guild_a} Question 1?"
            )
        )

        # With an image file, image embed appears before question embed
        img_file = Path(self.temp_dir.name) / "sample.png"
        img_file.write_bytes(b"pngbytes")
        q_with_img = self.db.add_question(
            guild_id=self.guild_a,
            question_text="Image Question?",
            choice_a="A",
            choice_b="B",
            choice_c="C",
            choice_d="D",
            correct_choice="A",
            explanation="Exp",
            created_by=845720492648300544,
            image_path=str(img_file),
            image_filename="sample.png",
        )
        embeds_with_img = bot._build_qotd_embeds(2, "December 19, 2026", q_with_img)
        self.assertEqual(len(embeds_with_img), 2)
        self.assertEqual(embeds_with_img[0].description, "# QOTD #2\n> December 19, 2026")
        self.assertEqual(embeds_with_img[0].image.url, "attachment://sample.png")
        assert embeds_with_img[1].description is not None
        self.assertTrue(embeds_with_img[1].description.startswith("Image Question?"))

    def test_delete_question_renumbers_and_cleans_up_image(self) -> None:
        self._seed_questions(self.guild_a, 2)
        img_file = Path(self.temp_dir.name) / "to_delete.png"
        img_file.write_bytes(b"pngbytes")
        q3 = self.db.add_question(
            guild_id=self.guild_a,
            question_text="Delete Me?",
            choice_a="A",
            choice_b="B",
            choice_c="C",
            choice_d="D",
            correct_choice="A",
            explanation="Exp",
            created_by=845720492648300544,
            image_path=str(img_file),
            image_filename="to_delete.png",
        )
        self.assertEqual(q3.question_number, 3)
        self._seed_questions(self.guild_a, 1)  # Becomes #4
        self._seed_questions(self.guild_b, 1)

        # Post #1 and #3 (skip #2)
        p1, _ = self.db.create_qotd(
            guild_id=self.guild_a, channel_id=999, posted_by=845720492648300544
        )
        p3, _ = self.db.create_qotd(
            guild_id=self.guild_a,
            channel_id=999,
            posted_by=845720492648300544,
            target_question_number=3,
        )
        assert p1 is not None and p3 is not None
        self.db.record_qotd_answer(qotd_id=p3.id, user_id=5001, selected_choice="A")

        # Delete #3 (which had image + post + response)
        res = self.db.delete_question(self.guild_a, 3)
        self.assertIsNotNone(res)
        assert res is not None
        deleted_q, new_total = res
        self.assertEqual(deleted_q.question_number, 3)
        self.assertEqual(new_total, 3)
        self.assertFalse(img_file.exists())

        # Former #4 shifted to #3; current_question_num shifted 3 -> 2
        shifted = self.db.get_question_by_number(self.guild_a, 3)
        assert shifted is not None
        self.assertEqual(shifted.question_text, f"Guild {self.guild_a} Question 1?")
        self.assertEqual(self.db.get_question_status(self.guild_a), (2, 3))

        # Deleted QOTD post #3 is gone; guild_b untouched
        self.assertIsNone(
            self.db.record_qotd_answer(qotd_id=p3.id, user_id=5002, selected_choice="A")
        )
        self.assertEqual(self.db.get_question_status(self.guild_b), (0, 1))
        self.assertIsNone(self.db.delete_question(self.guild_a, 99))

    def test_leaderboard_pagination_and_checkxp(self) -> None:
        for uid in range(1, 24):
            self.db.adjust_xp(self.guild_a, uid, uid * 5)

        # 23 users -> 3 pages (10, 10, 3)
        page1 = self.db.get_leaderboard_page(self.guild_a, requester_id=2, page=1, page_size=10)
        self.assertEqual((page1.page, page1.total_pages, page1.total_users), (1, 3, 23))
        self.assertEqual([e.rank for e in page1.entries], list(range(1, 11)))
        self.assertIsNotNone(page1.requester_entry)
        embed1 = bot._build_leaderboard_embed(page1, viewer_id=2)
        assert embed1.description is not None
        self.assertIn("\n...\n**22. <@2> - 10 XP**", embed1.description)
        self.assertEqual(embed1.footer.text, "Page 1/3 | Total ranked: 23")

        # Page 3 includes user 2 (rank 22) bolded directly in list, no '...'
        page3 = self.db.get_leaderboard_page(self.guild_a, requester_id=2, page=99, page_size=10)
        self.assertEqual(page3.page, 3)
        self.assertEqual([e.rank for e in page3.entries], [21, 22, 23])
        self.assertIsNone(page3.requester_entry)
        embed3 = bot._build_leaderboard_embed(page3, viewer_id=2)
        assert embed3.description is not None
        self.assertIn("**22. <@2> - 10 XP**", embed3.description)
        self.assertNotIn("...", embed3.description)

        # get_user_rank for ranked, unranked, and separate guild
        self.assertEqual(self.db.get_user_rank(self.guild_a, 23), (1, 115, 23))
        self.assertEqual(self.db.get_user_rank(self.guild_a, 9999), (24, 0, 23))
        self.assertEqual(self.db.get_user_rank(self.guild_b, 23), (1, 0, 0))


if __name__ == "__main__":
    unittest.main()
