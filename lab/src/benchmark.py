from __future__ import annotations

import json
import tempfile
import unicodedata
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from agent_advanced import AdvancedAgent
from agent_baseline import BaselineAgent
from config import load_config


@dataclass
class BenchmarkRow:
    agent_name: str
    agent_tokens_only: int
    prompt_tokens_processed: int
    recall_score: float
    response_quality: float
    memory_growth_bytes: int
    compactions: int


def _norm(text: str) -> str:
    return unicodedata.normalize("NFC", text or "").casefold()


def load_conversations(path: Path) -> list[dict[str, Any]]:
    """Read JSON conversations from disk."""

    return json.loads(Path(path).read_text(encoding="utf-8"))


def recall_points(answer: str, expected: list[str]) -> float:
    """Return 0 / 0.5 / 1 depending on how many expected facts appear."""

    if not expected:
        return 0.0
    normalized_answer = _norm(answer)
    hits = sum(1 for item in expected if _norm(item) in normalized_answer)
    if hits == len(expected):
        return 1.0
    if hits > 0:
        return 0.5
    return 0.0


def heuristic_quality(answer: str, expected: list[str]) -> float:
    """Lightweight offline quality heuristic in [0, 5] based on recall and conciseness."""

    cleaned = (answer or "").strip()
    if not cleaned:
        return 0.0
    score = recall_points(cleaned, expected) * 4.0
    # +1.0 for a non-empty, concise response
    if len(cleaned) <= 500:
        score += 1.0
    else:
        score += 0.5
    return round(min(5.0, max(0.0, score)), 2)


def run_agent_benchmark(agent_name: str, agent, conversations: list[dict[str, Any]], config) -> BenchmarkRow:
    """Evaluate one agent over a list of conversations using fresh recall threads."""

    seen_users: set[str] = set()
    initial_memory: dict[str, int] = {}
    threads: list[str] = []
    recall_scores: list[float] = []
    quality_scores: list[float] = []

    for conv_idx, conv in enumerate(conversations):
        conv_id = str(conv.get("id", f"conv-{conv_idx}"))
        user_id = str(conv["user_id"])
        if user_id not in initial_memory:
            initial_memory[user_id] = agent.memory_file_size(user_id)
        seen_users.add(user_id)

        train_thread = f"{conv_id}__train_{conv_idx}"
        threads.append(train_thread)
        for turn in conv.get("turns", []):
            agent.reply(user_id, train_thread, turn)

        for q_idx, rq in enumerate(conv.get("recall_questions", [])):
            recall_thread = f"{conv_id}__recall_{conv_idx}_{q_idx}"
            threads.append(recall_thread)
            result = agent.reply(user_id, recall_thread, rq["question"])
            answer = result["response"]
            expected = rq.get("expected_contains", [])
            recall_scores.append(recall_points(answer, expected))
            quality_scores.append(heuristic_quality(answer, expected))

    agent_tokens_only = sum(agent.token_usage(t) for t in threads)
    prompt_tokens_processed = sum(agent.prompt_token_usage(t) for t in threads)
    compactions = sum(agent.compaction_count(t) for t in threads)
    memory_growth_bytes = sum(agent.memory_file_size(u) - initial_memory[u] for u in seen_users)

    avg_recall = sum(recall_scores) / len(recall_scores) if recall_scores else 0.0
    avg_quality = sum(quality_scores) / len(quality_scores) if quality_scores else 0.0

    return BenchmarkRow(
        agent_name=agent_name,
        agent_tokens_only=agent_tokens_only,
        prompt_tokens_processed=prompt_tokens_processed,
        recall_score=round(avg_recall, 4),
        response_quality=round(avg_quality, 4),
        memory_growth_bytes=memory_growth_bytes,
        compactions=compactions,
    )


def format_rows(rows: list[BenchmarkRow]) -> str:
    """Format benchmark rows as a markdown table."""

    headers = (
        "| Agent | Agent tokens only | Prompt tokens processed | "
        "Cross-session recall | Response quality | Memory growth (bytes) | Compactions |"
    )
    separator = "|---|---:|---:|---:|---:|---:|---:|"
    lines = [headers, separator]
    for r in rows:
        lines.append(
            f"| {r.agent_name} | {r.agent_tokens_only} | {r.prompt_tokens_processed} | "
            f"{r.recall_score:.4f} | {r.response_quality:.2f} | {r.memory_growth_bytes} | {r.compactions} |"
        )
    return "\n".join(lines)


def _run_suite(title: str, conversations: list[dict[str, Any]], base_config) -> None:
    rows: list[BenchmarkRow] = []
    for name, agent_cls in (("Baseline", BaselineAgent), ("Advanced", AdvancedAgent)):
        with tempfile.TemporaryDirectory() as tmp_dir:
            suite_config = replace(base_config, state_dir=Path(tmp_dir))
            agent = agent_cls(suite_config, force_offline=True)
            rows.append(run_agent_benchmark(name, agent, conversations, suite_config))
    print(f"\n### {title}\n")
    print(format_rows(rows))


def main() -> None:
    """Run both Standard and Long-Context Stress benchmark suites."""

    root = Path(__file__).resolve().parents[2]
    config = load_config(root)

    standard = load_conversations(root / "lab/raw-data/conversations.json")
    stress = load_conversations(root / "lab/raw-data/advanced_long_context.json")

    _run_suite("Standard Benchmark", standard, config)
    _run_suite("Long-Context Stress Benchmark", stress, config)


if __name__ == "__main__":
    main()
