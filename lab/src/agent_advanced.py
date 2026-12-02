from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from config import LabConfig, load_config
from memory_store import (
    CompactMemoryManager,
    UserProfileStore,
    answer_from_facts,
    estimate_tokens,
    extract_profile_updates,
    format_profile_markdown,
    merge_fact,
    parse_profile_markdown,
)
from model_provider import build_chat_model


@dataclass
class AgentContext:
    user_id: str
    memory_path: str


class AdvancedAgent:
    """Agent B / Advanced Agent: within-session + persistent `User.md` + compact memory."""

    def __init__(self, config: LabConfig | None = None, force_offline: bool = False) -> None:
        self.config = config or load_config()
        self.force_offline = force_offline
        self.profile_store = UserProfileStore(self.config.state_dir / "profiles")
        self.compact_memory = CompactMemoryManager(
            threshold_tokens=self.config.compact_threshold_tokens,
            keep_messages=self.config.compact_keep_messages,
        )
        self.thread_tokens: dict[str, int] = {}
        self.thread_prompt_tokens: dict[str, int] = {}
        self.langchain_agent = None

    def reply(self, user_id: str, thread_id: str, message: str) -> dict[str, Any]:
        if self.langchain_agent is not None and not self.force_offline:
            pass
        return self._reply_offline(user_id, thread_id, message)

    def token_usage(self, thread_id: str) -> int:
        return self.thread_tokens.get(thread_id, 0)

    def prompt_token_usage(self, thread_id: str) -> int:
        return self.thread_prompt_tokens.get(thread_id, 0)

    def memory_file_size(self, user_id: str) -> int:
        return self.profile_store.file_size(user_id)

    def compaction_count(self, thread_id: str) -> int:
        return self.compact_memory.compaction_count(thread_id)

    def _update_profile(self, user_id: str, updates: dict[str, str]) -> None:
        if not updates:
            return
        existing_text = self.profile_store.read_text(user_id)
        facts = parse_profile_markdown(existing_text)
        changed = False
        for key, value in updates.items():
            # Single-valued fields: latest wins (correction); interests/style are merged.
            value = merge_fact(key, facts.get(key, ""), value)
            if value and facts.get(key) != value:
                facts[key] = value
                changed = True
        if changed:
            self.profile_store.write_text(user_id, format_profile_markdown(facts))

    def _reply_offline(self, user_id: str, thread_id: str, message: str) -> dict[str, Any]:
        updates = extract_profile_updates(message)
        self._update_profile(user_id, updates)

        self.compact_memory.append(thread_id, "user", message)

        prompt_tokens = self._estimate_prompt_context_tokens(user_id, thread_id, message)
        self.thread_prompt_tokens[thread_id] = self.thread_prompt_tokens.get(thread_id, 0) + prompt_tokens

        reply_text = self._offline_response(user_id, thread_id, message)
        self.compact_memory.append(thread_id, "assistant", reply_text)

        turn_tokens = estimate_tokens(message) + estimate_tokens(reply_text)
        self.thread_tokens[thread_id] = self.thread_tokens.get(thread_id, 0) + turn_tokens

        return {
            "response": reply_text,
            "prompt_tokens": prompt_tokens,
            "mode": "offline",
        }

    def _estimate_prompt_context_tokens(self, user_id: str, thread_id: str, message: str) -> int:
        """Prompt = profile + summary + recent messages, with the current user message exactly once."""

        profile_text = self.profile_store.read_text(user_id)
        ctx = self.compact_memory.context(thread_id)
        summary_text = str(ctx.get("summary", ""))
        recent_messages: list[dict[str, str]] = ctx.get("messages", [])  # type: ignore[assignment]
        recent_tokens = sum(estimate_tokens(m["content"]) for m in recent_messages)
        # With keep_messages=0 the current message may already have been compacted away.
        last = recent_messages[-1] if recent_messages else None
        if not last or last["role"] != "user" or last["content"] != message:
            recent_tokens += estimate_tokens(message)
        return estimate_tokens(profile_text) + estimate_tokens(summary_text) + recent_tokens

    def _offline_response(self, user_id: str, thread_id: str, message: str) -> str:
        profile_text = self.profile_store.read_text(user_id)
        facts = parse_profile_markdown(profile_text)
        if not facts and profile_text.strip():
            # Fallback if User.md was written in freeform markdown outside key-value format
            facts = extract_profile_updates(profile_text)
        return answer_from_facts(
            message,
            facts,
            empty_reply="Mình chưa có thông tin đó trong hồ sơ.",
        )

    def _maybe_build_langchain_agent(self):
        return build_chat_model(self.config.model)
