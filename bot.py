from __future__ import annotations

import os
import re
import sys
import uuid
from pathlib import Path
from typing import Optional

import discord
from discord import app_commands
from discord.ext import commands
from dotenv import load_dotenv

from db import Database, Question, format_display_date, local_now

ALLOWED_ROLE_ID = 1557260044876390480
ALLOWED_USER_ID = 845720492648300544
OPEN_ACCESS_GUILD_ID = 1550935598624145551
QOTD_PING_ROLE_ID = 1583945457179295844

IMAGES_DIR = Path("data/images")
ALLOWED_IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".gif", ".webp"}
MAX_IMAGE_BYTES = 10 * 1024 * 1024


def has_admin_permission(interaction: discord.Interaction) -> bool:
    """Return True if in the open-access server, or if user/role matches admin permissions."""
    if interaction.guild_id == OPEN_ACCESS_GUILD_ID:
        return True
    if interaction.user.id == ALLOWED_USER_ID:
        return True
    if isinstance(interaction.user, discord.Member):
        return any(role.id == ALLOWED_ROLE_ID for role in interaction.user.roles)
    return False


def admin_only():
    """App command check restricting command access to the configured role or user."""

    def predicate(interaction: discord.Interaction) -> bool:
        return has_admin_permission(interaction)

    return app_commands.check(predicate)


def _extract_image_extension(attachment: discord.Attachment) -> Optional[str]:
    """Validate an attachment is a supported image and return its file extension."""
    ext = Path(attachment.filename).suffix.lower()
    content_type = (attachment.content_type or "").lower()

    if content_type.startswith("image/"):
        if ext in ALLOWED_IMAGE_EXTENSIONS:
            return ext
        subtype = content_type.split("/", 1)[1].split(";", 1)[0].strip()
        mapped = {
            "png": ".png",
            "jpeg": ".jpg",
            "jpg": ".jpg",
            "gif": ".gif",
            "webp": ".webp",
        }.get(subtype)
        return mapped

    if ext in ALLOWED_IMAGE_EXTENSIONS:
        return ext
    return None


def _build_question_file(question: Question) -> Optional[discord.File]:
    """Create a discord.File for a stored question image if present on disk."""
    if not question.image_path or not question.image_filename:
        return None
    path = Path(question.image_path)
    if not path.is_file():
        return None
    return discord.File(path, filename=question.image_filename)


def _has_stored_image(question: Question) -> bool:
    return bool(
        question.image_path
        and question.image_filename
        and Path(question.image_path).is_file()
    )


def _build_qotd_embeds(
    question_number: int, date_str: str, question: Question
) -> list[discord.Embed]:
    """Build rich embed(s) for a posted QOTD message, placing any image before the question."""
    choices_block = (
        f"{question.question_text}\n\n"
        f"**A.** {question.choice_a}\n"
        f"**B.** {question.choice_b}\n"
        f"**C.** {question.choice_c}\n"
        f"**D.** {question.choice_d}"
    )
    header_block = f"# QOTD #{question_number}\n> {date_str}"
    color = discord.Color.blurple()
    if _has_stored_image(question):
        header_embed = discord.Embed(
            description=header_block,
            color=color,
        )
        header_embed.set_image(url=f"attachment://{question.image_filename}")
        body_embed = discord.Embed(description=choices_block, color=color)
        return [header_embed, body_embed]

    single_embed = discord.Embed(
        description=f"{header_block}\n\n{choices_block}",
        color=color,
    )
    return [single_embed]


def _build_admin_question_embeds(question: Question) -> list[discord.Embed]:
    """Build ephemeral preview embed(s) for /getquestion, placing any image before the question."""
    body_block = (
        f"{question.question_text}\n\n"
        f"**A.** {question.choice_a}\n"
        f"**B.** {question.choice_b}\n"
        f"**C.** {question.choice_c}\n"
        f"**D.** {question.choice_d}\n\n"
        f"**Correct Answer:** {question.correct_choice}\n"
        f"**Explanation:** {question.explanation}"
    )
    color = discord.Color.greyple()
    if _has_stored_image(question):
        header_embed = discord.Embed(
            description=f"# Question #{question.question_number}",
            color=color,
        )
        header_embed.set_image(url=f"attachment://{question.image_filename}")
        body_embed = discord.Embed(description=body_block, color=color)
        return [header_embed, body_embed]

    single_embed = discord.Embed(
        description=f"# Question #{question.question_number}\n\n{body_block}",
        color=color,
    )
    return [single_embed]


class QotdChoiceButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"qotd:(?P<qotd_id>\d+):(?P<choice>[ABCD])",
):
    """Persistent button representing one answer choice (A, B, C, or D) for a QOTD."""

    def __init__(self, qotd_id: int, choice: str) -> None:
        super().__init__(
            discord.ui.Button(
                label=choice,
                style=discord.ButtonStyle.primary,
                custom_id=f"qotd:{qotd_id}:{choice}",
            )
        )
        self.qotd_id = qotd_id
        self.choice = choice

    @classmethod
    async def from_custom_id(
        cls,
        interaction: discord.Interaction,
        item: discord.ui.Item,
        match: re.Match[str],
        /,
    ) -> QotdChoiceButton:
        qotd_id = int(match.group("qotd_id"))
        choice = match.group("choice")
        return cls(qotd_id=qotd_id, choice=choice)

    async def callback(self, interaction: discord.Interaction) -> None:
        client = interaction.client
        if not isinstance(client, MastermindBot):
            await interaction.response.send_message(
                "Bot instance is not configured.", ephemeral=True
            )
            return

        result = client.db.record_qotd_answer(
            qotd_id=self.qotd_id,
            user_id=interaction.user.id,
            selected_choice=self.choice,
        )
        if result is None:
            await interaction.response.send_message(
                "This QOTD could not be found.", ephemeral=True
            )
            return

        if result.already_answered:
            await interaction.response.send_message(
                f"You already selected **{result.selected_choice}** for this QOTD. "
                "You cannot select another answer.",
                ephemeral=True,
            )
            return

        status_line = (
            "Correct!"
            if result.is_correct
            else f"Incorrect. The correct answer was **{result.correct_choice}**."
        )

        if result.is_previous_qotd:
            breakdown = "Previous QOTD (no XP awarded)"
        else:
            xp_parts = [f"QOTD completed: +{result.participation_xp} XP"]
            if result.correct_xp > 0:
                xp_parts.append(f"Correct answer: +{result.correct_xp} XP")
            if result.streak_bonus_xp > 0:
                xp_parts.append(f"7 consecutive QOTDs bonus: +{result.streak_bonus_xp} XP")
            breakdown = "\n".join(xp_parts)
        message = (
            f"**{status_line}**\n\n"
            f"**Explanation:** {result.explanation}\n\n"
            f"{breakdown}\n"
            f"**XP Gained:** +{result.xp_gained} XP\n"
            f"**Total XP:** {result.total_xp} XP"
        )
        await interaction.response.send_message(message, ephemeral=True)


class QotdView(discord.ui.View):
    """Persistent view containing A, B, C, and D answer buttons for a QOTD."""

    def __init__(self, qotd_id: int) -> None:
        super().__init__(timeout=None)
        for letter in ("A", "B", "C", "D"):
            self.add_item(QotdChoiceButton(qotd_id=qotd_id, choice=letter))


class MastermindBot(commands.Bot):
    """Discord bot managing per-server QOTD, XP, and leaderboard."""

    def __init__(self, db: Optional[Database] = None, guild_id: Optional[int] = None) -> None:
        intents = discord.Intents.default()
        super().__init__(command_prefix="!", intents=intents)
        self.db = db or Database()
        self.guild_id = guild_id
        IMAGES_DIR.mkdir(parents=True, exist_ok=True)
        self._register_commands()

    async def setup_hook(self) -> None:
        self.add_dynamic_items(QotdChoiceButton)

        if self.guild_id is not None:
            guild = discord.Object(id=self.guild_id)
            self.tree.copy_global_to(guild=guild)
            await self.tree.sync(guild=guild)
        else:
            await self.tree.sync()

    async def on_ready(self) -> None:
        if self.user is not None:
            print(f"Logged in as {self.user} (ID: {self.user.id})")

    def _register_commands(self) -> None:
        @self.tree.error
        async def on_app_command_error(
            interaction: discord.Interaction, error: app_commands.AppCommandError
        ) -> None:
            if isinstance(error, app_commands.CheckFailure):
                msg = "You do not have permission to use this command."
                if interaction.response.is_done():
                    await interaction.followup.send(msg, ephemeral=True)
                else:
                    await interaction.response.send_message(msg, ephemeral=True)
                return
            raise error

        @self.tree.command(name="add", description="Add XP points to a user.")
        @app_commands.guild_only()
        @admin_only()
        @app_commands.describe(
            user="User to add XP to",
            points="Amount of XP points to add",
        )
        async def add_xp(
            interaction: discord.Interaction,
            user: discord.User,
            points: app_commands.Range[int, 1, 1_000_000],
        ) -> None:
            if interaction.guild_id is None:
                await interaction.response.send_message(
                    "This command can only be used inside a server.", ephemeral=True
                )
                return
            _, new_xp = self.db.adjust_xp(interaction.guild_id, user.id, points)
            await interaction.response.send_message(
                f"Added {points} XP to {user.mention}. Total XP: {new_xp} XP."
            )

        @self.tree.command(name="remove", description="Remove XP points from a user.")
        @app_commands.guild_only()
        @admin_only()
        @app_commands.describe(
            user="User to remove XP from",
            points="Amount of XP points to remove",
        )
        async def remove_xp(
            interaction: discord.Interaction,
            user: discord.User,
            points: app_commands.Range[int, 1, 1_000_000],
        ) -> None:
            if interaction.guild_id is None:
                await interaction.response.send_message(
                    "This command can only be used inside a server.", ephemeral=True
                )
                return
            prev_xp, new_xp = self.db.adjust_xp(interaction.guild_id, user.id, -points)
            removed = prev_xp - new_xp
            await interaction.response.send_message(
                f"Removed {removed} XP from {user.mention}. Total XP: {new_xp} XP."
            )

        @self.tree.command(name="question", description="Add a QOTD question to this server's database.")
        @app_commands.guild_only()
        @admin_only()
        @app_commands.describe(
            question="The question text",
            choice_a="Answer choice A",
            choice_b="Answer choice B",
            choice_c="Answer choice C",
            choice_d="Answer choice D",
            correct_answer="The correct answer choice",
            explanation="Explanation shown after a user answers",
            image="Optional image for the question",
        )
        @app_commands.choices(
            correct_answer=[
                app_commands.Choice(name="A", value="A"),
                app_commands.Choice(name="B", value="B"),
                app_commands.Choice(name="C", value="C"),
                app_commands.Choice(name="D", value="D"),
            ]
        )
        async def add_question_cmd(
            interaction: discord.Interaction,
            question: app_commands.Range[str, 1, 1500],
            choice_a: app_commands.Range[str, 1, 300],
            choice_b: app_commands.Range[str, 1, 300],
            choice_c: app_commands.Range[str, 1, 300],
            choice_d: app_commands.Range[str, 1, 300],
            correct_answer: app_commands.Choice[str],
            explanation: app_commands.Range[str, 1, 1000],
            image: Optional[discord.Attachment] = None,
        ) -> None:
            if interaction.guild_id is None:
                await interaction.response.send_message(
                    "This command can only be used inside a server.", ephemeral=True
                )
                return

            await interaction.response.defer(ephemeral=True)

            saved_path: Optional[str] = None
            saved_filename: Optional[str] = None

            if image is not None:
                ext = _extract_image_extension(image)
                if ext is None:
                    await interaction.followup.send(
                        "Invalid image attachment. Supported formats: PNG, JPG, JPEG, GIF, WEBP.",
                        ephemeral=True,
                    )
                    return
                if image.size > MAX_IMAGE_BYTES:
                    await interaction.followup.send(
                        "Image attachment is too large (maximum 10 MB).",
                        ephemeral=True,
                    )
                    return

                try:
                    data = await image.read()
                except discord.HTTPException as exc:
                    await interaction.followup.send(
                        f"Failed to download image attachment: {exc}",
                        ephemeral=True,
                    )
                    return

                if len(data) > MAX_IMAGE_BYTES:
                    await interaction.followup.send(
                        "Image attachment is too large (maximum 10 MB).",
                        ephemeral=True,
                    )
                    return

                filename = f"{uuid.uuid4().hex}{ext}"
                target = IMAGES_DIR / filename
                target.write_bytes(data)
                saved_path = str(target)
                saved_filename = filename

            created = self.db.add_question(
                guild_id=interaction.guild_id,
                question_text=question,
                choice_a=choice_a,
                choice_b=choice_b,
                choice_c=choice_c,
                choice_d=choice_d,
                correct_choice=correct_answer.value,
                explanation=explanation,
                created_by=interaction.user.id,
                image_path=saved_path,
                image_filename=saved_filename,
            )
            _, total = self.db.get_question_status(interaction.guild_id)
            await interaction.followup.send(
                f"Added Question #{created.question_number} (Total questions: {total}).",
                ephemeral=True,
            )

        @self.tree.command(
            name="getquestion",
            description="Display a stored question.",
        )
        @app_commands.guild_only()
        @admin_only()
        @app_commands.describe(number="Question number to display")
        async def get_question_cmd(
            interaction: discord.Interaction,
            number: app_commands.Range[int, 1, 1_000_000],
        ) -> None:
            if interaction.guild_id is None:
                await interaction.response.send_message(
                    "This command can only be used inside a server.", ephemeral=True
                )
                return

            question = self.db.get_question_by_number(interaction.guild_id, number)
            if question is None:
                await interaction.response.send_message(
                    f"Question #{number} was not found.",
                    ephemeral=True,
                )
                return

            embeds = _build_admin_question_embeds(question)
            file = _build_question_file(question)
            if file is not None:
                await interaction.response.send_message(embeds=embeds, file=file)
            else:
                await interaction.response.send_message(embeds=embeds)

        @self.tree.command(
            name="deletequestion",
            description="Delete a question by its question number.",
        )
        @app_commands.guild_only()
        @admin_only()
        @app_commands.describe(number="Question number to delete")
        async def delete_question_cmd(
            interaction: discord.Interaction,
            number: app_commands.Range[int, 1, 1_000_000],
        ) -> None:
            if interaction.guild_id is None:
                await interaction.response.send_message(
                    "This command can only be used inside a server.", ephemeral=True
                )
                return

            deleted_result = self.db.delete_question(interaction.guild_id, number)
            if deleted_result is None:
                await interaction.response.send_message(
                    f"Question #{number} was not found.",
                    ephemeral=True,
                )
                return

            _, total = deleted_result
            await interaction.response.send_message(
                f"Deleted Question #{number} (Total questions: {total}).",
                ephemeral=True,
            )

        @self.tree.command(
            name="currentquestionnum",
            description="Show the current question number and total questions.",
        )
        @app_commands.guild_only()
        @admin_only()
        async def current_question_num_cmd(interaction: discord.Interaction) -> None:
            if interaction.guild_id is None:
                await interaction.response.send_message(
                    "This command can only be used inside a server.", ephemeral=True
                )
                return

            current_num, total = self.db.get_question_status(interaction.guild_id)
            await interaction.response.send_message(
                f"Current question: {current_num}/{total}",
                ephemeral=True,
            )

        @self.tree.command(
            name="qotd",
            description="Post the next Question of the Day (or skip to a specific number) in this channel.",
        )
        @app_commands.guild_only()
        @admin_only()
        @app_commands.describe(number="Optional question number to skip to")
        async def qotd_cmd(
            interaction: discord.Interaction,
            number: Optional[app_commands.Range[int, 1, 1_000_000]] = None,
        ) -> None:
            if interaction.guild_id is None:
                await interaction.response.send_message(
                    "This command can only be used inside a server.", ephemeral=True
                )
                return

            channel = interaction.channel
            if channel is None or not isinstance(channel, discord.abc.Messageable):
                await interaction.response.send_message(
                    "Cannot send messages in this channel.",
                    ephemeral=True,
                )
                return

            await interaction.response.defer(ephemeral=True)
            now = local_now()
            post, err_msg = self.db.create_qotd(
                guild_id=interaction.guild_id,
                channel_id=channel.id,
                posted_by=interaction.user.id,
                target_question_number=number,
                now=now,
            )
            if post is None:
                await interaction.followup.send(
                    err_msg or "No question available.",
                    ephemeral=True,
                )
                return

            date_str = format_display_date(now)
            embeds = _build_qotd_embeds(post.question_number, date_str, post.question)
            file = _build_question_file(post.question)
            view = QotdView(qotd_id=post.id)

            try:
                if file is not None:
                    await channel.send(embeds=embeds, file=file)
                else:
                    await channel.send(embeds=embeds)
                choice_msg = await channel.send(
                    f"<@&{QOTD_PING_ROLE_ID}>\nSelect an answer:",
                    view=view,
                    allowed_mentions=discord.AllowedMentions(
                        roles=[discord.Object(id=QOTD_PING_ROLE_ID)]
                    ),
                )
            except (discord.Forbidden, discord.HTTPException) as exc:
                self.db.delete_qotd_post_and_revert(post.id, post.previous_question_num)
                await interaction.followup.send(
                    f"Failed to post QOTD in this channel: {exc}",
                    ephemeral=True,
                )
                return

            self.db.set_qotd_message_id(post.id, choice_msg.id)
            await interaction.followup.send(
                f"Posted QOTD #{post.question_number}.",
                ephemeral=True,
            )

        @self.tree.command(
            name="leaderboard",
            description="Show the top 10 XP leaderboard for this server.",
        )
        @app_commands.guild_only()
        async def leaderboard_cmd(interaction: discord.Interaction) -> None:
            if interaction.guild_id is None:
                await interaction.response.send_message(
                    "This command can only be used inside a server.", ephemeral=True
                )
                return

            snapshot = self.db.get_leaderboard(
                guild_id=interaction.guild_id,
                requester_id=interaction.user.id,
                limit=10,
            )
            if not snapshot.top_entries:
                embed = discord.Embed(
                    title="XP Leaderboard",
                    description="No XP has been recorded yet.",
                    color=discord.Color.gold(),
                )
                await interaction.response.send_message(embed=embed)
                return

            lines: list[str] = []
            for entry in snapshot.top_entries:
                line = f"{entry.rank}. <@{entry.user_id}> - {entry.xp} XP"
                if entry.user_id == interaction.user.id:
                    line = f"**{line}**"
                lines.append(line)

            if snapshot.requester_entry is not None:
                req = snapshot.requester_entry
                lines.append("...")
                lines.append(f"**{req.rank}. <@{req.user_id}> - {req.xp} XP**")

            embed = discord.Embed(
                title="XP Leaderboard",
                description="\n".join(lines),
                color=discord.Color.gold(),
            )
            await interaction.response.send_message(embed=embed)


def create_bot() -> MastermindBot:
    """Create and configure the Mastermind Discord bot instance."""
    raw_guild_id = (os.getenv("DISCORD_GUILD_ID") or "").strip()
    guild_id = int(raw_guild_id) if raw_guild_id.isdigit() else None
    return MastermindBot(guild_id=guild_id)


def main() -> None:
    """Load environment variables and start the Discord bot."""
    load_dotenv()
    token = (os.getenv("DISCORD_TOKEN") or "").strip()
    if not token:
        print("Error: DISCORD_TOKEN is not set in the environment or .env file.", file=sys.stderr)
        sys.exit(1)

    bot = create_bot()
    bot.run(token)


if __name__ == "__main__":
    main()
