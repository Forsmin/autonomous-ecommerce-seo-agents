"""Persian-aware text helpers shared by tools and agents.

Covers normalization (Arabic -> Persian letters, ZWNJ), tokenization, keyword
density, heading extraction, HTML/Markdown conversion and safe file slugs.
"""

from __future__ import annotations

import html as html_lib
import re
import unicodedata
from typing import Iterable

ZWNJ = "\u200c"

# Arabic letters that Persian writers/tools often mix with Persian letters.
_ARABIC_TO_PERSIAN = str.maketrans(
    {
        "ي": "ی",
        "ى": "ی",
        "ئ": "ی",
        "ك": "ک",
        "ة": "ه",
        "ۀ": "ه",
        "أ": "ا",
        "إ": "ا",
        "ؤ": "و",
        "\u0640": "",  # tatweel
    }
)

_DIACRITICS_RE = re.compile(r"[\u064B-\u065F\u0670]")
_PERSIAN_DIGITS = str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")
_ARABIC_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩", "۰۱۲۳۴۵۶۷۸۹")
_PUNCT_RE = re.compile(r"[^\w\u200c]+", flags=re.UNICODE)

# Common Persian stopwords (including ZWNJ-split verb prefixes).
PERSIAN_STOPWORDS: frozenset[str] = frozenset(
    """
    و در به از که این آن با را برای تا هم یا بر اما اگر همه هر یک دو سه های ها
    است هست بود بود که شد شده شدن شود میشوند میشود میشوند میشوند باشند باشد
    می نمی بی چه چی کی کجا چگونه چطور چرا آیا نیز نه بله خود شما ما من او ایشان
    آنها آنان اینها اینان چنین چنان مثل مانند بین میان روی زیر بالا پیش پس بعد قبل
    دیگر دیگران برخی بعضی تمام کلی خیلی بسیار بیشتر کمتر ترین تر ترین‌ها
    داشت دارد دارند داشتند داشتیم داشتید کرد کردن کردیم کردید کردند کند کنند
    کند میکند میکنند میکرد میکردند کرده کرده‌اند نموده بدون روی درباره دربارهٔ
    توسط نزد طبق طی چون زیرا بنابراین همچنین البته فقط حتی حال اینکه اینکه
    بتوان بتواند باید نباید شاید حتما واقعاً خیلی آیا کدام چقدر
    the a an and or of to in for on with is are be by at from this that
    """.split()
)


# -----------------------------------------------------------------------------
# Normalization and tokenization
# -----------------------------------------------------------------------------
def normalize_persian(text: str) -> str:
    """Normalize Persian text for display and matching without changing meaning."""
    if not text:
        return ""
    value = unicodedata.normalize("NFC", str(text))
    value = value.translate(_ARABIC_TO_PERSIAN)
    value = _DIACRITICS_RE.sub("", value)
    value = value.replace("\u00a0", " ").replace("\u200f", "").replace("\u200e", "")
    value = re.sub(r"[ \t\r\f\v]+", " ", value)
    value = re.sub(r"\n{3,}", "\n\n", value)
    return value.strip()


def normalize_for_match(text: str) -> str:
    """Aggressive normalization for keyword matching (ZWNJ and punctuation -> space)."""
    value = normalize_persian(text).replace(ZWNJ, " ").casefold()
    value = _PUNCT_RE.sub(" ", value)
    return re.sub(r"\s+", " ", value).strip()


def tokenize(text: str) -> list[str]:
    """Persian-aware word tokens."""
    normalized = normalize_for_match(text)
    return [token for token in normalized.split(" ") if token]


def count_words(text: str) -> int:
    return len(tokenize(text))


def to_persian_digits(text: str) -> str:
    value = str(text).translate(_ARABIC_DIGITS)
    return value.translate(_PERSIAN_DIGITS)


_EN_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")


def to_english_digits(text: str) -> str:
    """Convert Persian/Arabic digits to ASCII digits (for model codes and feeds)."""
    return str(text or "").translate(_EN_DIGITS)


def normalize_model_code(text: str) -> str:
    """Standardize a model code: ASCII digits, uppercase latin letters, no spaces."""
    value = to_english_digits(str(text or "")).strip()
    return re.sub(r"[^A-Za-z0-9-]", "", value).upper()


_MIXED_MODEL_TOKEN_RE = re.compile(r"[A-Za-z0-9۰-۹٠-٩-]*[A-Za-z][A-Za-z0-9۰-۹٠-٩-]*")


def normalize_model_codes_in_text(text: str) -> str:
    """Convert Persian/Arabic digits inside alphanumeric model codes to ASCII.

    Example: ``S۴۱۴۵۲Z۸`` -> ``S41452Z8`` so Google, Torob and Emalls match the
    exact model code. Plain Persian numbers and normal words stay unchanged.
    """
    value = str(text or "")

    def repl(match: re.Match[str]) -> str:
        token = match.group(0)
        if any(ch.isdigit() for ch in token):
            converted = to_english_digits(token)
            if any(ch.isdigit() for ch in converted):
                return normalize_model_code(converted)
        return token

    return _MIXED_MODEL_TOKEN_RE.sub(repl, value)


def contains_keyword(text: str, keyword: str) -> bool:
    """True when the exact keyword phrase occurs OR all meaningful tokens co-occur closely."""
    haystack = f" {normalize_for_match(text)} "
    needle = normalize_for_match(keyword)
    if not needle:
        return False
    if f" {needle} " in haystack:
        return True

    kw_tokens = [t for t in tokenize(keyword) if t not in PERSIAN_STOPWORDS]
    if len(kw_tokens) < 2:
        return False

    text_tokens = tokenize(text)
    if not all(t in text_tokens for t in kw_tokens):
        return False

    # Sliding window check: all meaningful keyword tokens appear within a window of len(kw_tokens) + 5 words
    window_size = len(kw_tokens) + 5
    if len(text_tokens) <= window_size:
        return True
    for i in range(len(text_tokens) - window_size + 1):
        window = set(text_tokens[i : i + window_size])
        if all(t in window for t in kw_tokens):
            return True
    return False


def count_phrase_occurrences(tokens: list[str], phrase_tokens: list[str]) -> int:
    """Count non-overlapping occurrences of a token phrase (supports natural Persian filler words)."""
    if not tokens or not phrase_tokens:
        return 0
    core_tokens = [t for t in phrase_tokens if t not in PERSIAN_STOPWORDS] or phrase_tokens
    size = len(core_tokens)
    window_size = size + 3 if size >= 3 else size
    count = 0
    index = 0
    while index <= len(tokens) - size:
        window = tokens[index : index + window_size]
        if all(t in window for t in core_tokens):
            count += 1
            index += window_size
        else:
            index += 1
    return count


def keyword_density_percent(text: str, keyword: str) -> float:
    """Keyword density percentage: occurrences * keyword length / total words * 100."""
    tokens = tokenize(text)
    phrase_tokens = [t for t in tokenize(keyword) if t not in PERSIAN_STOPWORDS] or tokenize(keyword)
    if not tokens or not phrase_tokens:
        return 0.0
    occurrences = count_phrase_occurrences(tokens, phrase_tokens)
    return round(occurrences * len(phrase_tokens) / len(tokens) * 100.0, 2)



def keyword_token_coverage(text: str, keyword: str) -> float:
    """Fraction of keyword tokens that appear anywhere in the text (0..1)."""
    keyword_tokens = tokenize(keyword)
    if not keyword_tokens:
        return 0.0
    text_tokens = set(tokenize(text))
    found = sum(1 for token in keyword_tokens if token in text_tokens)
    return round(found / len(keyword_tokens), 2)


def count_phrase_occurrences(tokens: list[str], phrase_tokens: list[str]) -> int:
    """Count non-overlapping occurrences of a token phrase."""
    if not tokens or not phrase_tokens or len(phrase_tokens) > len(tokens):
        return 0
    size = len(phrase_tokens)
    count = 0
    index = 0
    while index <= len(tokens) - size:
        if tokens[index : index + size] == phrase_tokens:
            count += 1
            index += size
        else:
            index += 1
    return count


def keyword_occurrences(text: str, keyword: str) -> int:
    return count_phrase_occurrences(tokenize(text), tokenize(keyword))


def keyword_density_percent(text: str, keyword: str) -> float:
    """Keyword density percentage: occurrences * keyword length / total words * 100."""
    tokens = tokenize(text)
    phrase_tokens = tokenize(keyword)
    if not tokens or not phrase_tokens:
        return 0.0
    occurrences = count_phrase_occurrences(tokens, phrase_tokens)
    return round(occurrences * len(phrase_tokens) / len(tokens) * 100.0, 2)


def extract_frequent_phrases(text: str, top_n: int = 15) -> list[tuple[str, int]]:
    """Extract frequent LSI-like unigrams and bigrams (Persian stopwords removed)."""
    tokens = [t for t in tokenize(text) if len(t) >= 3 and not t.isdigit() and not re.fullmatch(r"[a-z]+", t)]
    content = [t for t in tokens if t not in PERSIAN_STOPWORDS]
    counts: dict[str, int] = {}

    for token in content:
        counts[token] = counts.get(token, 0) + 1

    for first, second in zip(tokens, tokens[1:]):
        if first in PERSIAN_STOPWORDS or second in PERSIAN_STOPWORDS:
            continue
        if first == second:
            continue
        bigram = f"{first} {second}"
        counts[bigram] = counts.get(bigram, 0) + 1

    scored: list[tuple[str, int]] = []
    for phrase, count in counts.items():
        word_len = len(phrase.split(" "))
        if word_len == 1 and count < 2:
            continue
        if word_len == 2 and count < 2:
            continue
        score = int(count * (1 + 0.5 * (word_len - 1)))
        scored.append((phrase, score))

    scored.sort(key=lambda item: (-item[1], -len(item[0]), item[0]))
    return [(phrase, score) for phrase, score in scored[:top_n]]


def truncate_at_word(text: str, max_chars: int) -> str:
    """Cut text at a word boundary without mid-word cuts or dangling punctuation."""
    value = re.sub(r"\s+", " ", (text or "").strip())
    if len(value) <= max_chars:
        return value
    cut = value[:max_chars]
    if " " in cut:
        cut = cut.rsplit(" ", 1)[0]
    cut = cut.rstrip(" ،,.;:!?-–—|")
    return cut.strip()


def extract_markdown_headings(markdown: str) -> list[tuple[int, str]]:
    """Return (level, heading) pairs for markdown H2-H4 lines."""
    found: list[tuple[int, str]] = []
    for line in (markdown or "").splitlines():
        match = re.match(r"^\s{0,3}(#{2,4})\s+(.+?)\s*#*\s*$", line)
        if match:
            found.append((len(match.group(1)), match.group(2).strip()))
    return found


def has_heading_with_keyword(markdown: str, keyword: str) -> bool:
    return any(contains_keyword(heading, keyword) for _, heading in extract_markdown_headings(markdown))


def safe_slug(value: str, fallback: str = "page") -> str:
    """Make a filesystem-safe slug that keeps Persian letters."""
    text = (value or "").strip()
    text = re.sub(r"^https?://(www\.)?", "", text)
    text = text.split("?")[0].split("#")[0].strip("/")
    if "/" in text:
        text = text.rsplit("/", 1)[-1]
    text = normalize_persian(text)
    text = re.sub(r"[^\w\u0600-\u06FF-]+", "-", text, flags=re.UNICODE)
    text = re.sub(r"-{2,}", "-", text).strip("-_")
    return (text or fallback)[:60]


# -----------------------------------------------------------------------------
# HTML / Markdown
# -----------------------------------------------------------------------------
def html_to_text(html: str) -> str:
    """Extract visible text from HTML (fallback-safe if bs4 is unavailable)."""
    if not html:
        return ""
    try:
        from bs4 import BeautifulSoup

        soup = BeautifulSoup(html, "html.parser")
        for tag in soup(["script", "style", "noscript", "svg", "template"]):
            tag.decompose()
        text = soup.get_text(separator=" ")
    except Exception:
        text = re.sub(r"<[^>]+>", " ", html)
    return normalize_persian(text)


def _escape_md_inline(text: str) -> str:
    """Escape first, then apply a small safe subset of inline markdown."""
    escaped = html_lib.escape(text, quote=False)

    def _link(match: re.Match[str]) -> str:
        label, url = match.group(1), match.group(2)
        safe_url = url.strip()
        if not re.match(r"^(https?://|/|#)", safe_url):
            return label
        return f'<a href="{html_lib.escape(safe_url, quote=True)}">{label}</a>'

    escaped = re.sub(r"\[([^\]]+)\]\(([^)\s]+)\)", _link, escaped)
    escaped = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", escaped)
    escaped = re.sub(r"(?<!\*)\*(?!\s)(.+?)(?<!\s)\*(?!\*)", r"<em>\1</em>", escaped)
    return escaped


def markdown_to_html(markdown: str) -> str:
    """Convert a small markdown subset (H2-H4, bold/italic, lists, links, paragraphs) to HTML."""
    lines = (markdown or "").replace("\r\n", "\n").replace("\r", "\n").strip().split("\n")
    out: list[str] = []
    open_list: str | None = None

    def close_list() -> None:
        nonlocal open_list
        if open_list:
            out.append(f"</{open_list}>")
            open_list = None

    for raw_line in lines:
        line = raw_line.strip()
        if not line:
            close_list()
            continue

        heading = re.match(r"^(#{2,4})\s+(.*)$", line)
        if heading:
            close_list()
            level = len(heading.group(1))
            out.append(f"<h{level}>{_escape_md_inline(heading.group(2).strip())}</h{level}>")
            continue

        bullet = re.match(r"^[-*•]\s+(.*)$", line)
        if bullet:
            if open_list != "ul":
                close_list()
                out.append("<ul>")
                open_list = "ul"
            out.append(f"<li>{_escape_md_inline(bullet.group(1))}</li>")
            continue

        numbered = re.match(r"^(\d+)[.)]\s+(.*)$", line)
        if numbered:
            if open_list != "ol":
                close_list()
                out.append("<ol>")
                open_list = "ol"
            out.append(f"<li>{_escape_md_inline(numbered.group(2))}</li>")
            continue

        close_list()
        out.append(f"<p>{_escape_md_inline(line)}</p>")

    close_list()
    return "\n".join(out)


def first_sentences(text: str, count: int = 2) -> str:
    """Return roughly the first `count` sentences (for short schema descriptions)."""
    plain = html_to_text(text)
    if not plain:
        return ""
    sentences = re.split(r"(?<=[.!؟?])\s+", plain)
    return " ".join(sentences[:count]).strip()


def unique_preserve_order(items: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for item in items:
        key = normalize_for_match(item)
        if key and key not in seen:
            seen.add(key)
            result.append(item.strip())
    return result
