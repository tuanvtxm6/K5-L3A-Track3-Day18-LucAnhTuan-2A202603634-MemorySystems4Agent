from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from agent_advanced import AdvancedAgent
from agent_baseline import BaselineAgent
from config import load_config
from memory_store import CompactMemoryManager, UserProfileStore


def make_config(tmp_path: Path):
    """Build an isolated config for tests with a low compaction threshold."""

    base = load_config()
    state_dir = tmp_path / "state"
    state_dir.mkdir(parents=True, exist_ok=True)
    return replace(
        base,
        state_dir=state_dir,
        compact_threshold_tokens=120,
        compact_keep_messages=2,
    )


def test_user_markdown_read_write_edit(tmp_path: Path) -> None:
    """Verify `User.md` can be created, updated, and edited."""

    store = UserProfileStore(tmp_path / "profiles")
    assert store.read_text("alice") == ""
    assert store.file_size("alice") == 0

    path = store.write_text("alice", "# User Profile\n- location: Đà Nẵng\n")
    assert path.exists()
    assert "Đà Nẵng" in store.read_text("alice")
    assert store.file_size("alice") > 0

    assert store.edit_text("alice", "Đà Nẵng", "Huế") is True
    assert "Huế" in store.read_text("alice")
    assert "Đà Nẵng" not in store.read_text("alice")
    assert store.edit_text("alice", "không tồn tại", "X") is False


def test_compact_trigger(tmp_path: Path) -> None:
    """Verify long threads trigger compaction while preserving recent messages."""

    manager = CompactMemoryManager(threshold_tokens=80, keep_messages=2)
    manager.append("t1", "user", "Mình tên là Minh.")
    for idx in range(6):
        manager.append("t1", "user", f"Đoạn hội thoại dài thứ {idx}. " * 15)

    ctx = manager.context("t1")
    assert manager.compaction_count("t1") >= 1
    assert len(ctx["messages"]) == 2
    assert "Minh" in str(ctx["summary"])


def test_cross_session_recall(tmp_path: Path) -> None:
    """Verify advanced remembers across sessions and baseline does not."""

    cfg = make_config(tmp_path)
    baseline = BaselineAgent(cfg, force_offline=True)
    advanced = AdvancedAgent(cfg, force_offline=True)

    intro = "Mình tên là Lan Anh. Mình đang ở Huế."
    baseline.reply("u1", "session_1", intro)
    advanced.reply("u1", "session_1", intro)

    restarted_advanced = AdvancedAgent(cfg, force_offline=True)
    base_ans = baseline.reply("u1", "session_2", "Mình tên gì và đang ở đâu?")["response"].casefold()
    adv_ans = restarted_advanced.reply("u1", "session_2", "Mình tên gì và đang ở đâu?")["response"].casefold()

    assert "lan anh" not in base_ans
    assert "lan anh" in adv_ans and "huế" in adv_ans


def test_compact_reduces_prompt_load_on_long_thread(tmp_path: Path) -> None:
    """Compare prompt load of baseline vs advanced on a long thread."""

    cfg = make_config(tmp_path)
    baseline = BaselineAgent(cfg, force_offline=True)
    advanced = AdvancedAgent(cfg, force_offline=True)

    for idx in range(15):
        msg = f"Thông tin kỹ thuật dài dòng số {idx}. " * 12
        baseline.reply("reader", "long_thread", msg)
        advanced.reply("reader", "long_thread", msg)

    assert advanced.compaction_count("long_thread") > 0
    assert 0 < advanced.prompt_token_usage("long_thread") < baseline.prompt_token_usage("long_thread")
