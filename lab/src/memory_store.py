from __future__ import annotations

import hashlib
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

from vi_text import find_known_locations, normalize_text, split_sentences

# Schema gợi ý (CHO SẴN): các field mà câu hỏi recall trong `lab/raw-data/` cần tới.
# Không bắt buộc lưu đúng dạng key-value này (lưu câu khẳng định nguyên văn rồi truy xuất
# theo từ khoá cũng được); tách fact thành field có cấu trúc là hướng bonus "Entity extraction".
PROFILE_FIELDS = {
    "name": "Tên",
    "location": "Nơi ở hiện tại",
    "profession": "Nghề nghiệp hiện tại",
    "response_style": "Style trả lời mong muốn",
    "interests": "Mối quan tâm kỹ thuật",
    "favorite_drink": "Đồ uống yêu thích",
    "favorite_food": "Món ăn yêu thích",
    "pet": "Thú cưng",
}

# ---------------------------------------------------------------------------
# Token estimator
# ---------------------------------------------------------------------------


def estimate_tokens(text: str) -> int:
    """Estimate token count deterministically from stripped character length (~4 chars/token)."""

    cleaned = (text or "").strip()
    if not cleaned:
        return 0
    return max(1, (len(cleaned) + 3) // 4)


# ---------------------------------------------------------------------------
# Persistent profile store
# ---------------------------------------------------------------------------

# Plain IDs are lowercase only: Windows/macOS file systems are case-insensitive, so
# "Alice" and "alice" must never map to the same folder. Trailing dots are also
# stripped by Windows, so they are not allowed in a plain ID either.
_SAFE_ID_RE = re.compile(r"^[a-z0-9_-][a-z0-9._-]*(?<!\.)$")
_WINDOWS_RESERVED = {"con", "prn", "aux", "nul"} | {f"com{i}" for i in range(1, 10)} | {
    f"lpt{i}" for i in range(1, 10)
}


@dataclass
class UserProfileStore:
    """Persistent storage for per-user `User.md` files."""

    root_dir: Path

    def path_for(self, user_id: str) -> Path:
        if not isinstance(user_id, str) or not user_id.strip():
            raise ValueError("user_id must be a non-empty string")
        raw = user_id.strip()
        if any(bad in raw for bad in ("..", "/", "\\", ":", "\x00")):
            raise ValueError(f"Unsafe user_id: {user_id!r}")
        if _SAFE_ID_RE.match(raw) and raw.split(".")[0] not in _WINDOWS_RESERVED:
            safe_id = raw
        else:
            # Any other ID gets a slug + hash of the exact original string. The "~"
            # separator can never appear in a plain ID, so the two namespaces cannot collide.
            slug = re.sub(r"[^a-z0-9_-]+", "_", raw.casefold()).strip("_")[:40] or "user"
            digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]
            safe_id = f"{slug}~{digest}"
        root_resolved = self.root_dir.resolve()
        candidate = (self.root_dir / safe_id / "User.md").resolve()
        if not candidate.is_relative_to(root_resolved):
            raise ValueError(f"Path escapes root_dir for user_id: {user_id!r}")
        return self.root_dir / safe_id / "User.md"

    def read_text(self, user_id: str) -> str:
        path = self.path_for(user_id)
        if not path.exists():
            return ""
        return path.read_text(encoding="utf-8")

    def write_text(self, user_id: str, content: str) -> Path:
        path = self.path_for(user_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        return path

    def edit_text(self, user_id: str, search_text: str, replacement: str) -> bool:
        if not search_text:
            return False
        current = self.read_text(user_id)
        if search_text not in current:
            return False
        self.write_text(user_id, current.replace(search_text, replacement, 1))
        return True

    def file_size(self, user_id: str) -> int:
        path = self.path_for(user_id)
        if not path.exists():
            return 0
        return path.stat().st_size


# ---------------------------------------------------------------------------
# Fact extraction (rule-based, offline)
# ---------------------------------------------------------------------------

_SELF = r"(?:mình|tôi|em|tớ)"

# Substrings that mark a sentence as a question / recall request.
_QUESTION_CUES = (
    "phải không",
    "đúng không",
    "hay không",
    "có biết",
    "có nhớ",
    "là gì",
    "là ai",
    "ở đâu",
    "làm gì",
    "nghề gì",
    "con gì",
    "bao nhiêu",
    "thế nào",
    "ra sao",
    "đâu là",
    "đâu mới là",
    "nhắc lại giúp",
    "nhắc lại cho",
    "nhắc giúp",
)
# A sentence starting with one of these is a request, unless the speaker is
# restating facts "cho chắc" (to be sure).
_REQUEST_PREFIXES = (
    "nhắc lại",
    "tóm tắt",
    "kể lại",
    "hãy nhắc",
    "hãy tóm tắt",
    "bạn nhắc",
    "bạn tóm tắt",
    "bạn thử nhớ",
    "cho mình biết",
    "cho tôi biết",
)

# Clause boundaries: punctuation and contrastive conjunctions. A correction usually
# puts the old value and the new value in different clauses.
_CLAUSE_SPLIT_RE = re.compile(r"[,;:]+|\b(?:nhưng|chứ|dù|mặc dù|tuy|trong khi)\b", re.IGNORECASE)

# Location: clause-level cues meaning "this place is NOT where I live now".
_LOCATION_NEGATIVE_CUES = (
    "không còn",
    "không sống",
    "không ở",
    "không phải nơi",
    "chỉ là nơi",
    "lúc đầu",
    "trước đó",
    "trước đây",
    "hồi trước",
    "từng ở",
    "từng sống",
    "đừng lấy",
    "có nhắc",
    "như ví dụ",
)
# Location: temporary presence (trip, meeting, event) is not a place of residence.
_LOCATION_TEMPORARY_CUES = (
    "công tác",
    "họp",
    "hội thảo",
    "hội nghị",
    "du lịch",
    "đi chơi",
    "nghỉ mát",
    "ghé",
    "thăm",
    "bay ra",
    "bay vào",
    "quá cảnh",
    "tuần sau",
    "tháng sau",
    "hôm qua",
    "sắp đi",
    "sẽ đi",
)
_RESIDENCE_RE = re.compile(r"\b(?:ở|sống|định cư|nơi ở|chuyển|dọn)\b", re.IGNORECASE)
_LOCATION_WINDOW_CUE_RE = re.compile(r"\b(?:ở|sống|sang|về|ra|vào|tại|là)\b", re.IGNORECASE)

# Profession: words that make a phrase look like a job title.
_ROLE_RE = re.compile(
    r"\b(?:engineer|developer|dev|programmer|kỹ sư|lập trình viên|bác sĩ|y tá|dược sĩ|giáo viên|"
    r"giảng viên|sinh viên|học sinh|designer|thiết kế|manager|quản lý|trưởng nhóm|kế toán|analyst|"
    r"scientist|nhà khoa học|researcher|nghiên cứu viên|tester|qa|product owner|marketer|luật sư|"
    r"freelancer|founder|cto|ceo|consultant|tư vấn viên|kiến trúc sư|architect|nhân viên|chuyên viên|"
    r"intern|thực tập sinh|lead|devops|mlops|sre|admin)\b",
    re.IGNORECASE,
)
_PROFESSION_NEGATIVE_CUES = (
    "đùa",
    "không còn",
    "không phải",
    "không làm",
    "nghề cũ",
    "từng làm",
    "trước đây",
    "hồi trước",
    "thông tin cũ",
    "giả sử",
    "nếu",
    "hay là",
)
_PROF_VALUE = r"(?P<v>[^,.;!?]{2,50}?)"
_PROF_END = (
    r"(?=\s+(?:cho|ở|tại|nữa|nhé|nha|để|vì|và|nhưng|chứ|rồi|không đổi|từ|với|trong|ạ)\b|[,.;!?]|$)"
)
# (pattern, needs_role_word): explicit "nghề ... là X" does not need a job keyword.
_PROFESSION_PATTERNS: tuple[tuple[re.Pattern[str], bool], ...] = (
    (
        re.compile(
            r"\bnghề(?:\s+nghiệp)?(?:\s+hiện\s+tại)?(?:\s+của\s+" + _SELF + r")?(?:\s+thì)?(?:\s+vẫn)?"
            r"(?:\s+là|\s*:)\s+" + _PROF_VALUE + _PROF_END,
            re.IGNORECASE,
        ),
        False,
    ),
    (re.compile(r"^\s*nghề\s+(?!nghiệp\b)" + _PROF_VALUE + _PROF_END, re.IGNORECASE), False),
    (
        re.compile(
            r"\bchuyển\s+(?:từ\s+[^,.;]{1,40}?\s+)?sang\s+(?:làm\s+)?(?:nghề\s+)?" + _PROF_VALUE + _PROF_END,
            re.IGNORECASE,
        ),
        True,
    ),
    (re.compile(r"\blàm\s+(?!việc\b|gì\b)(?:nghề\s+)?" + _PROF_VALUE + _PROF_END, re.IGNORECASE), True),
    (
        re.compile(
            r"\b" + _SELF + r"\s+(?:(?:vẫn|hiện|đang|giờ|bây giờ)\s+)*là\s+(?:một\s+|1\s+)?" + _PROF_VALUE + _PROF_END,
            re.IGNORECASE,
        ),
        True,
    ),
)

# Name: "mình tên là X", "tên mình là X", "gọi mình là X", or a list item "tên X".
# The look-behinds avoid "con mình tên Bi" / "bạn mình tên Lan" (someone else's name).
_NAME_PREFIX_RE = re.compile(
    r"(?<!con\s)(?<!bé\s)(?<!bạn\s)(?<!vợ\s)(?<!chồng\s)\b" + _SELF + r"\s+tên\s+(?:là\s+)?"
    r"|\btên\s+(?:của\s+)?" + _SELF + r"\s+(?:là\s+)?"
    r"|\bgọi\s+" + _SELF + r"\s+là\s+"
    r"|^\s*tên\s+(?:là\s+)?",
    re.IGNORECASE,
)

_ITEM_END = r"(?=\s+(?:như cũ|nhưng|và|mỗi|vào|lúc|khi|để|vì|nhé|nha|lắm|cho)\b|[,.;!?]|$)"
_DRINK_PATTERNS = (
    re.compile(
        r"\bđồ\s+uống\s+(?:yêu\s+thích|ưa\s+thích|ruột|quen\s+thuộc)(?:\s+(?:nhất|của\s+" + _SELF + r"))*"
        r"(?:\s+(?:thì|vẫn))*\s*(?:là|:)\s+(?P<v>[^,.;!?]{2,40}?)" + _ITEM_END,
        re.IGNORECASE,
    ),
    re.compile(
        r"\b" + _SELF + r"\s+(?:(?:rất|cực|vẫn|hay|thường)\s+)*(?:thích|mê|nghiện|ghiền|hay|thường|vẫn)\s+uống\s+"
        r"(?P<v>[^,.;!?]{2,40}?)" + _ITEM_END,
        re.IGNORECASE,
    ),
)
_FOOD_PATTERNS = (
    re.compile(
        r"\bmón(?:\s+ăn)?\s+(?:yêu\s+thích|ưa\s+thích|ruột|khoái|tủ)(?:\s+(?:nhất|của\s+" + _SELF + r"))*"
        r"(?:\s+(?:thì|vẫn))*\s*(?:là|:)\s+(?P<v>[^,.;!?]{2,40}?)" + _ITEM_END,
        re.IGNORECASE,
    ),
    re.compile(
        r"\bmón(?:\s+ăn)?\s+(?:mà\s+)?" + _SELF + r"\s+(?:thích|mê)\s+nhất\s+(?:là|:)\s+(?P<v>[^,.;!?]{2,40}?)"
        + _ITEM_END,
        re.IGNORECASE,
    ),
    re.compile(
        r"\b" + _SELF + r"\s+(?:(?:rất|cực|vẫn)\s+)*(?:thích|mê|ghiền)\s+ăn\s+(?P<v>[^,.;!?]{2,40}?)" + _ITEM_END,
        re.IGNORECASE,
    ),
    re.compile(
        r"\băn\s+(?P<v>[^,.;!?]{2,40}?)\s+(?:và|,)[^.!?]*\bmón\s+(?:ruột|khoái|tủ|yêu\s+thích)",
        re.IGNORECASE,
    ),
)

_PET_BREEDS = r"corgi|poodle|husky|shiba|alaska|golden|pug|chihuahua|phốc sóc|becgie|ba tư|anh lông ngắn"
_PET_TRIGGER_RE = re.compile(r"\bnuôi\b|\b" + _SELF + r"\s+có\s+(?:một\s+|1\s+)?(?:con|bé|chú|em)\b", re.IGNORECASE)
_PET_RE = re.compile(
    r"\b(?P<sp>(?:chó|mèo)(?:\s+(?:" + _PET_BREEDS + r"))?|(?:" + _PET_BREEDS + r")|thỏ|hamster|vẹt|chim|rùa|cá\s+\w+)\b"
    r"(?:\s+tên\s+(?P<n>\S+))?",
    re.IGNORECASE,
)

_INTEREST_TRIGGER_RE = re.compile(
    r"\b" + _SELF + r"\s+(?:(?:đang|vẫn|rất|cũng|còn)\s+)*"
    r"(?:thích(?!\s+(?:uống|ăn|hơn|cách|câu|style|kiểu))|quan tâm(?:\s+nhiều)?\s+(?:đến|tới)|"
    r"đam mê|hứng thú với|mê)\s+(?P<rest>[^.;!?]+)",
    re.IGNORECASE,
)
_INTEREST_SKIP_PREFIXES = (
    "cách", "câu", "style", "kiểu", "nghe", "chạy", "đi ", "uống", "ăn", "xem", "đọc", "ngủ", "so sánh", "làm",
)
# "tin này", "bài đó": refers to the current context, not a stable interest.
_INTEREST_DEICTIC_RE = re.compile(r"\b(?:này|đó|kia|ấy)\b", re.IGNORECASE)
_INTEREST_STOP_RE = re.compile(r"\s+(?:vì|để|khi|nếu|hơn là)\b.*$", re.IGNORECASE)
# The field is "technical interests": keep items with a tech term — a token containing an
# uppercase Latin letter (Python, AI, RAG, MLOps), a common lowercase tech word, or a
# Vietnamese technical word. Hobbies such as food/drink are dropped.
_TECH_ITEM_RE = re.compile(
    r"\b[a-z0-9+#.-]*[A-Z][A-Za-z0-9+#.-]*\b"
    r"|\b(?:benchmark|markdown|memory|backend|frontend|data|devops|mlops|cloud|docker|kubernetes|api|llm|agent|"
    r"python|javascript|typescript|java|rust|golang|sql|web|mobile|security|testing|database)\b"
    r"|học máy|trí tuệ|lập trình|dữ liệu|phần mềm|bảo mật|công nghệ|kỹ thuật|thuật toán"
)


def _fold(text: str) -> str:
    return unicodedata.normalize("NFC", text or "").casefold()


def _split_clauses(sentence: str) -> list[str]:
    return [c.strip() for c in _CLAUSE_SPLIT_RE.split(normalize_text(sentence)) if c and c.strip()]


def _is_question(sentence: str) -> bool:
    if sentence.rstrip().endswith("?"):
        return True
    folded = _fold(sentence).strip()
    if folded.startswith(_REQUEST_PREFIXES) and "cho chắc" not in folded:
        return True
    return any(cue in folded for cue in _QUESTION_CUES)


def _take_capitalized(text: str, max_words: int = 4) -> str:
    """Take consecutive capitalized words (a proper name) from the start of `text`."""

    words: list[str] = []
    for raw in text.split():
        word = raw.strip(".,;:!?\"'()")
        if not word or not word[0].isupper():
            break
        words.append(word)
        if raw[-1] in ".,;:!?" or len(words) >= max_words:
            break
    return " ".join(words)


def _extract_name(sentence: str) -> str | None:
    found: str | None = None
    for clause in _split_clauses(sentence):
        for match in _NAME_PREFIX_RE.finditer(clause):
            name = _take_capitalized(clause[match.end():])
            if name:
                found = name
    return found


def _extract_location_from_sentence(sentence: str) -> str | None:
    found: str | None = None
    for clause in _split_clauses(sentence):
        locs = find_known_locations(clause)
        if not locs:
            continue
        folded = _fold(clause)
        if any(cue in folded for cue in _LOCATION_NEGATIVE_CUES):
            continue
        if any(cue in folded for cue in _LOCATION_TEMPORARY_CUES):
            continue
        # "từ A sang B": the destination is the new place.
        if len(locs) >= 2 and re.search(r"\btừ\b", folded) and re.search(r"\b(?:sang|về|thành|ra|vào)\b", folded):
            found = locs[-1][0]
            continue
        if not _RESIDENCE_RE.search(folded):
            continue
        for name, pos in reversed(locs):
            window = folded[max(0, pos - 25):pos]
            if _LOCATION_WINDOW_CUE_RE.search(window):
                found = name
                break
    return found


def _extract_profession_from_sentence(sentence: str) -> str | None:
    found: str | None = None
    for clause in _split_clauses(sentence):
        folded = _fold(clause)
        if any(cue in folded for cue in _PROFESSION_NEGATIVE_CUES):
            continue
        for pattern, needs_role in _PROFESSION_PATTERNS:
            match = pattern.search(clause)
            if not match:
                continue
            value = match.group("v").strip(" .,:;")
            if not value or _fold(value).split()[0] in {"gì", "cũ", "mới", "nghiệp"}:
                continue
            if needs_role and not _ROLE_RE.search(value):
                continue
            found = value
            break
    return found


def _extract_with_patterns(sentence: str, patterns: tuple[re.Pattern[str], ...]) -> str | None:
    found: str | None = None
    for clause in _split_clauses(sentence) + [sentence]:
        folded = _fold(clause)
        if re.search(r"\b(?:không|chẳng|chưa|bỏ)\b", folded):
            continue
        for pattern in patterns:
            match = pattern.search(clause)
            if match:
                value = match.group("v").strip(" .,:;")
                if value:
                    found = value
                    break
        if found:
            break
    return found


def _extract_pet(sentence: str) -> str | None:
    for clause in _split_clauses(sentence):
        folded = _fold(clause)
        if re.search(r"\b(?:không|chưa)\s+(?:nuôi|có)\b", folded):
            continue
        trigger = _PET_TRIGGER_RE.search(clause)
        if not trigger:
            continue
        match = _PET_RE.search(clause, trigger.end())
        if not match:
            continue
        species = normalize_text(match.group("sp"))
        name = (match.group("n") or "").strip(".,;:!?\"'()")
        if name and name[0].isupper():
            return f"{species} tên {name}"
        return species
    return None


def _extract_interests(sentence: str) -> list[str]:
    items: list[str] = []
    for match in _INTEREST_TRIGGER_RE.finditer(sentence):
        rest = _INTEREST_STOP_RE.sub("", match.group("rest"))
        for part in re.split(r",|\bvà\b|\bcùng\b", rest):
            item = part.strip(" .:")
            folded = _fold(item)
            if not item or len(item) > 40 or folded.startswith(_INTEREST_SKIP_PREFIXES):
                continue
            if _INTEREST_DEICTIC_RE.search(folded) or not _TECH_ITEM_RE.search(item):
                continue
            if item not in items:
                items.append(item)
    return items


def _extract_style(folded: str) -> str | None:
    if not any(k in folded for k in ("trả lời", "style", "giải thích", "trình bày")):
        return None
    parts: list[str] = []
    if "ngắn" in folded or re.search(r"\bgọn\b", folded):
        parts.append("ngắn gọn")
    if "chi tiết" in folded:
        parts.append("chi tiết")
    bullet = re.search(r"(\d+)\s+(?:bullet|gạch đầu dòng|ý)\b", folded)
    if bullet:
        parts.append(f"{bullet.group(1)} bullet")
    elif "bullet" in folded or "gạch đầu dòng" in folded:
        parts.append("bullet ngắn")
    if "từng bước" in folded:
        parts.append("từng bước")
    if "ví dụ thực chiến" in folded:
        parts.append("có ví dụ thực chiến")
    elif "ví dụ" in folded:
        parts.append("có ví dụ thực tế")
    if "trade-off" in folded or "đánh đổi" in folded:
        parts.append("nhấn trade-off")
    return ", ".join(parts) if parts else None


def extract_profile_updates(message: str) -> dict[str, str]:
    """Convert raw user text into stable profile facts, ignoring questions and noise.

    Sentences are processed in order, so a later statement in the same message
    (e.g. a correction) overrides an earlier one.
    """

    updates: dict[str, str] = {}
    for sentence in split_sentences(message):
        if not sentence or _is_question(sentence):
            continue
        folded = _fold(sentence)

        name = _extract_name(sentence)
        if name:
            updates["name"] = name

        loc = _extract_location_from_sentence(sentence)
        if loc:
            updates["location"] = loc

        prof = _extract_profession_from_sentence(sentence)
        if prof:
            updates["profession"] = prof

        drink = _extract_with_patterns(sentence, _DRINK_PATTERNS)
        if drink:
            updates["favorite_drink"] = drink

        food = _extract_with_patterns(sentence, _FOOD_PATTERNS)
        if food:
            updates["favorite_food"] = food

        pet = _extract_pet(sentence)
        if pet:
            updates["pet"] = pet

        style = _extract_style(folded)
        if style:
            updates["response_style"] = merge_style(updates.get("response_style", ""), style)

        interests = _extract_interests(sentence)
        if interests:
            updates["interests"] = merge_interests(updates.get("interests", ""), ", ".join(interests))

    return updates


def merge_interests(existing: str, new: str, max_items: int = 6) -> str:
    """Interests are additive: union old and new items (case-insensitive), newest kept last."""

    items: list[str] = []
    for part in (existing or "").split(",") + (new or "").split(","):
        item = part.strip()
        if not item:
            continue
        items = [x for x in items if x.casefold() != item.casefold()]
        items.append(item)
    return ", ".join(items[-max_items:])


def _style_group(part: str) -> str:
    if part in ("ngắn gọn", "chi tiết"):
        return "length"
    if "bullet" in part:
        return "bullet"
    if part.startswith("có ví dụ"):
        return "example"
    return part


def merge_style(existing: str, new: str) -> str:
    """Style is a set of independent preferences: a new part replaces only the old part
    in the same group (length / bullet / example kind), other parts are kept."""

    parts = [p.strip() for p in (existing or "").split(",") if p.strip()]
    for part in (p.strip() for p in (new or "").split(",")):
        if not part:
            continue
        group = _style_group(part)
        parts = [p for p in parts if _style_group(p) != group]
        parts.append(part)
    order = ("length", "bullet", "example")
    return ", ".join(sorted(parts, key=lambda p: order.index(_style_group(p)) if _style_group(p) in order else 3))


def merge_fact(key: str, existing: str, new: str) -> str:
    """Single-valued fields: latest value wins (correction). Set-like fields are merged."""

    if key == "interests":
        return merge_interests(existing, new)
    if key == "response_style":
        return merge_style(existing, new)
    return new


# ---------------------------------------------------------------------------
# Summary + compact memory
# ---------------------------------------------------------------------------

SUMMARY_SNIPPET_CHARS = 90
SUMMARY_MAX_SNIPPETS = 4
SUMMARY_MAX_CHARS = 450


def _snippet_lines(messages: list[dict[str, str]]) -> list[str]:
    lines: list[str] = []
    for msg in messages:
        content = normalize_text(msg.get("content", ""))
        if not content:
            continue
        snippet = content[:SUMMARY_SNIPPET_CHARS].rstrip()
        if len(content) > SUMMARY_SNIPPET_CHARS:
            snippet += "..."
        line = f"{msg.get('role', 'user')}: {snippet}"
        if line not in lines:
            lines.append(line)
    return lines


def _format_fact_line(facts: dict[str, str]) -> str:
    return "Facts: " + "; ".join(f"{k}={v}" for k, v in facts.items()) if facts else ""


def _build_summary(facts: dict[str, str], snippet_lines: list[str], max_items: int) -> str:
    """Fact line is always kept whole; only the snippet body is trimmed."""

    fact_line = _format_fact_line(facts)
    body_lines = snippet_lines[-max_items:] if max_items > 0 else []
    body = "\n".join(body_lines)
    budget = max(80, SUMMARY_MAX_CHARS - len(fact_line) - 1)
    if len(body) > budget:
        body = body[-budget:]
        body = body[body.find("\n") + 1:] if "\n" in body else body
    return "\n".join(part for part in (fact_line, body) if part).strip()


def summarize_messages(messages: list[dict[str, str]], max_items: int = 6) -> str:
    """Create a compact summary of older messages while preserving key facts."""

    if not messages:
        return ""
    facts: dict[str, str] = {}
    for msg in messages:
        if msg.get("role") == "user":
            facts.update(extract_profile_updates(normalize_text(msg.get("content", ""))))
    return _build_summary(facts, _snippet_lines(messages), max_items)


@dataclass
class CompactMemoryManager:
    """Compact memory manager for long threads."""

    threshold_tokens: int
    keep_messages: int
    state: dict[str, dict[str, object]] = field(default_factory=dict)

    def _ensure_thread(self, thread_id: str) -> dict[str, object]:
        if thread_id not in self.state:
            self.state[thread_id] = {
                "messages": [],
                "summary": "",
                "summary_facts": {},
                "summary_lines": [],
                "compactions": 0,
            }
        return self.state[thread_id]

    def _thread_tokens(self, thread_state: dict[str, object]) -> int:
        summary = str(thread_state.get("summary", ""))
        messages = thread_state.get("messages", [])
        msg_tokens = sum(estimate_tokens(m["content"]) for m in messages)  # type: ignore[index]
        return estimate_tokens(summary) + msg_tokens

    def append(self, thread_id: str, role: str, content: str) -> None:
        thread_state = self._ensure_thread(thread_id)
        messages: list[dict[str, str]] = thread_state["messages"]  # type: ignore[assignment]
        messages.append({"role": role, "content": content})

        keep = max(0, self.keep_messages)
        if len(messages) <= keep or self._thread_tokens(thread_state) <= self.threshold_tokens:
            return

        split_at = len(messages) - keep
        older, recent = messages[:split_at], messages[split_at:]
        if not older:
            return

        # Facts from the previous summary are inherited; newer messages override older
        # values (correction), because they are applied in chronological order.
        facts: dict[str, str] = thread_state["summary_facts"]  # type: ignore[assignment]
        for msg in older:
            if msg["role"] == "user":
                for key, value in extract_profile_updates(msg["content"]).items():
                    facts[key] = merge_fact(key, facts.get(key, ""), value)

        lines: list[str] = thread_state["summary_lines"]  # type: ignore[assignment]
        for line in _snippet_lines(older):
            if line in lines:
                lines.remove(line)
            lines.append(line)
        del lines[:-SUMMARY_MAX_SNIPPETS]

        thread_state["summary"] = _build_summary(facts, lines, SUMMARY_MAX_SNIPPETS)
        thread_state["messages"] = list(recent)
        thread_state["compactions"] = int(thread_state["compactions"]) + 1  # type: ignore[arg-type]

    def context(self, thread_id: str) -> dict[str, object]:
        thread_state = self.state.get(thread_id)
        if not thread_state:
            return {"messages": [], "summary": "", "compactions": 0}
        return {
            "messages": [dict(m) for m in thread_state["messages"]],  # type: ignore[attr-defined]
            "summary": str(thread_state["summary"]),
            "compactions": int(thread_state["compactions"]),  # type: ignore[arg-type]
        }

    def compaction_count(self, thread_id: str) -> int:
        thread_state = self.state.get(thread_id)
        if not thread_state:
            return 0
        return int(thread_state["compactions"])  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# Profile markdown + offline answering
# ---------------------------------------------------------------------------


def parse_profile_markdown(content: str) -> dict[str, str]:
    """Parse `- key: value` lines from `User.md` into a dict."""

    facts: dict[str, str] = {}
    for line in (content or "").splitlines():
        stripped = line.strip()
        if not stripped.startswith("- ") or ":" not in stripped:
            continue
        key, value = stripped[2:].split(":", 1)
        k = key.strip()
        v = value.strip()
        if k in PROFILE_FIELDS and v:
            facts[k] = v
    return facts


def format_profile_markdown(facts: dict[str, str]) -> str:
    """Format structured profile facts into a clean `User.md` document."""

    lines = ["# User Profile", ""]
    for key in PROFILE_FIELDS:
        if key in facts and facts[key].strip():
            lines.append(f"- {key}: {facts[key].strip()}")
    return "\n".join(lines) + "\n"


def is_question_message(message: str) -> bool:
    """Return True if the message is asking a question or requesting recall."""

    sentences = split_sentences(message)
    return any(_is_question(s) for s in sentences)


_REQUEST_FIELD_RES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("name", re.compile(r"\btên\b|\blà ai\b")),
    ("location", re.compile(r"ở đâu|nơi ở|\bcòn ở\b|\bđang ở\b|\bsống ở\b|nơi mình|đang sống")),
    ("profession", re.compile(r"\bnghề\b|\blàm gì\b|công việc")),
    ("response_style", re.compile(r"\bstyle\b|kiểu trả lời|cách trả lời")),
    ("interests", re.compile(r"quan tâm|sở thích")),
    ("favorite_drink", re.compile(r"đồ uống|\buống\b")),
    ("favorite_food", re.compile(r"món ăn|\băn\b")),
    ("pet", re.compile(r"\bnuôi\b|thú cưng|\bcon gì\b")),
)


def answer_from_facts(
    message: str,
    facts: dict[str, str],
    empty_reply: str = "Mình chưa có thông tin đó.",
) -> str:
    """Generate a deterministic, concise response from extracted profile facts."""

    if not is_question_message(message):
        return "Đã ghi nhận thông tin."

    q = _fold(message)
    requested = [key for key, pattern in _REQUEST_FIELD_RES if pattern.search(q)]

    if "tóm tắt" in q:
        for k in ("name", "profession", "interests"):
            if k not in requested:
                requested.append(k)

    if not requested:
        requested = [k for k in PROFILE_FIELDS if k in facts]

    parts: list[str] = []
    for key in requested:
        val = facts.get(key)
        if not val:
            continue
        label = PROFILE_FIELDS.get(key, key)
        parts.append(f"{label}: {val}")

    if not parts:
        return empty_reply

    style = facts.get("response_style", "").casefold()
    if "bullet" in style:
        return "\n".join(f"- {p}" for p in parts)
    return "; ".join(parts) + "."
