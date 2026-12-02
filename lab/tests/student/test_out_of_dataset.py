"""Out-of-dataset checks: paraphrases, noise, correction, path safety and summary inheritance.

Each case below is a regression test for a bug found while reviewing the first version.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from agent_advanced import AdvancedAgent
from config import load_config
from memory_store import CompactMemoryManager, UserProfileStore, extract_profile_updates


def make_config(tmp_path: Path):
    state_dir = tmp_path / "state"
    state_dir.mkdir(parents=True, exist_ok=True)
    return replace(load_config(), state_dir=state_dir)


@pytest.mark.parametrize(
    "sentence,key,value",
    [
        ("Tên tôi là Hoàng.", "name", "Hoàng"),
        ("Gọi mình là Minh Thư nhé.", "name", "Minh Thư"),
        ("Mình là kỹ sư dữ liệu.", "profession", "kỹ sư dữ liệu"),
        ("Mình làm data engineer ở công ty X.", "profession", "data engineer"),
        ("Mình đã chuyển từ frontend sang devops.", "profession", "devops"),
        ("Nhà mình ở Hải Phòng.", "location", "Hải Phòng"),
        ("Đồ uống yêu thích là trà đào.", "favorite_drink", "trà đào"),
        ("Món ăn yêu thích là bún chả.", "favorite_food", "bún chả"),
        ("Mình nuôi một con mèo tên Mướp.", "pet", "mèo tên Mướp"),
    ],
)
def test_paraphrased_facts_are_extracted(sentence: str, key: str, value: str) -> None:
    """Facts must be found from general phrasing, including a sentence-final period."""

    assert extract_profile_updates(sentence).get(key) == value


@pytest.mark.parametrize(
    "sentence,forbidden_key",
    [
        ("Tuần sau mình đi công tác ở Hà Nội.", "location"),
        ("Hôm qua mình ở Sài Gòn dự hội thảo.", "location"),
        ("Hôm nay mình làm việc ở quán cà phê gần nhà.", "profession"),
        ("Mình đang làm sạch benchmark data.", "profession"),
        ("Con mình tên Bi.", "name"),
        ("Mình không thích uống bia.", "favorite_drink"),
        ("Bạn có nhớ mình đang ở Huế không?", "location"),
    ],
)
def test_noise_and_questions_do_not_become_facts(sentence: str, forbidden_key: str) -> None:
    assert forbidden_key not in extract_profile_updates(sentence)


def test_interests_keep_tech_terms_and_drop_context_or_hobbies() -> None:
    assert extract_profile_updates("Mình thích Go, Kubernetes và bún bò.")["interests"] == "Go, Kubernetes"
    assert "interests" not in extract_profile_updates("Mình thích tin này vì nó thú vị.")
    assert "interests" not in extract_profile_updates("Mình thích so sánh giữa capex và opex.")


def test_trip_does_not_override_home_and_correction_wins(tmp_path: Path) -> None:
    agent = AdvancedAgent(make_config(tmp_path), force_offline=True)
    agent.reply("hoa", "t1", "Mình tên là Hoa. Mình sống ở Cần Thơ và làm giáo viên.")
    agent.reply("hoa", "t1", "Tuần sau mình đi công tác ở Đà Lạt.")
    agent.reply("hoa", "t1", "Mình không còn làm giáo viên nữa, giờ chuyển sang làm data analyst.")

    answer = AdvancedAgent(make_config(tmp_path), force_offline=True).reply(
        "hoa", "fresh", "Mình đang ở đâu và làm nghề gì?"
    )["response"].casefold()
    assert "cần thơ" in answer and "data analyst" in answer
    assert "đà lạt" not in answer and "giáo viên" not in answer


def test_partial_style_restatement_keeps_other_preferences(tmp_path: Path) -> None:
    agent = AdvancedAgent(make_config(tmp_path), force_offline=True)
    agent.reply("u", "t", "Mình muốn bạn trả lời ngắn gọn thành 3 bullet.")
    agent.reply("u", "t", "Mình thích cách trình bày có ví dụ thực chiến.")
    answer = agent.reply("u", "fresh", "Nhắc lại style trả lời mình thích.")["response"]
    assert "ngắn gọn" in answer and "3 bullet" in answer and "ví dụ thực chiến" in answer


def test_case_variant_user_ids_do_not_share_profile(tmp_path: Path) -> None:
    """Windows/macOS paths are case-insensitive: "Alice" and "alice" must still be separate."""

    store = UserProfileStore(tmp_path / "profiles")
    store.write_text("Alice", "upper")
    store.write_text("alice", "lower")
    assert store.read_text("Alice") == "upper"
    assert store.read_text("alice") == "lower"
    assert store.path_for("Alice").parent.name.casefold() != store.path_for("alice").parent.name.casefold()


def test_summary_inherits_facts_when_new_chunk_also_has_facts() -> None:
    """Second compaction must keep the name learned before the first compaction."""

    manager = CompactMemoryManager(threshold_tokens=60, keep_messages=2)
    manager.append("t", "user", "Mình tên là Minh. " + "bối cảnh " * 30)
    manager.append("t", "assistant", "ok " * 40)
    manager.append("t", "user", "đệm " * 40)
    first = manager.compaction_count("t")
    manager.append("t", "user", "Mình sống ở Huế. " + "bối cảnh " * 30)
    manager.append("t", "assistant", "ok " * 40)
    manager.append("t", "user", "đệm thêm " * 40)

    summary = manager.context("t")["summary"]
    assert manager.compaction_count("t") > first
    assert "name=Minh" in summary and "location=Huế" in summary
