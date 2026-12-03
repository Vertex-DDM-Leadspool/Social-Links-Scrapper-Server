"""Website Text Classifier for Medicare vs Medicare Advantage.

Combines weighted domain n-gram/phrase scoring (with section weighting,
sublinear term-frequency saturation, boilerplate masking, and contrast/negation
handling, and fuzzy phrase matching) with TF-IDF cosine similarity against
curated reference prototypes.
"""

from collections import Counter
from dataclasses import dataclass, field
from difflib import SequenceMatcher
import math
import re
from typing import Any, Dict, List, Optional, Sequence, Tuple


LABEL_MEDICARE = "Medicare"
LABEL_MEDICARE_ADVANTAGE = "Medicare Advantage"
LABEL_NON_MEDICARE = "Non-Medicare"
LABEL_UNCLASSIFIED = "Unclassified"

# Boilerplate disclaimer lines common to nearly all Medicare sites (CMS TPMO footer)
BOILERPLATE_PATTERNS = [
    re.compile(r"1-800-medicare", re.IGNORECASE),
    re.compile(r"medicare\.gov", re.IGNORECASE),
    re.compile(r"state health insurance (?:assistance )?program", re.IGNORECASE),
    re.compile(r"we do not offer every plan available in your area", re.IGNORECASE),
    re.compile(r"currently we represent \d+ organizations?", re.IGNORECASE),
]

# High-signal phrases checked fuzzily to tolerate common website typos.
# Generic "Medicare" is intentionally excluded to avoid noisy matches.
FUZZY_PHRASE_SIGNALS: List[Tuple[str, str, float, str]] = [
    ("medicare advantage", "medicare advantage", 5.0, "medicare_advantage"),
    ("medicare part c", "medicare part c", 4.5, "medicare_advantage"),
    ("original medicare", "original medicare", 5.0, "medicare"),
    ("medicare supplement", "medicare supplement", 5.0, "medicare"),
    ("medigap", "medigap", 5.0, "medicare"),
]

# Phrases indicating contrast/negation against Medicare Advantage
MA_NEGATION_PATTERNS = [
    re.compile(
        r"\b(?:unlike|instead of|rather than|alternative to|not a|not an|vs\.?|versus)\s+"
        r"(?:a\s+)?medicare\s+advantage\b",
        re.IGNORECASE,
    ),
]

# Weighted domain phrases: (compiled_regex, label_display, weight)
MEDICARE_ADVANTAGE_PATTERNS: List[Tuple[re.Pattern, str, float]] = [
    (re.compile(r"\bmedicare\s+advantage\b", re.IGNORECASE), "medicare advantage", 5.0),
    (re.compile(r"\bmedicare\s+part\s+c\b", re.IGNORECASE), "medicare part c", 4.5),
    (re.compile(r"\bpart\s+c\s+(?:plan|plans|coverage|benefit|benefits|option|options)\b", re.IGNORECASE), "part c plans", 4.0),
    (re.compile(r"\bma-?pd\b", re.IGNORECASE), "mapd", 4.5),
    (re.compile(r"\b(?:d-?snp|c-?snp|i-?snp)\b", re.IGNORECASE), "special needs plan (snp)", 4.0),
    (re.compile(r"\b(?:dual\s+eligible\s+special\s+needs|special\s+needs\s+plan)s?\b", re.IGNORECASE), "special needs plan", 4.0),
    (re.compile(r"\badvantage\s+plans?\b", re.IGNORECASE), "advantage plans", 3.5),
    (re.compile(r"\bmedicare\s+(?:hmo|ppo|pffs|msa|hmo-pos)\b", re.IGNORECASE), "medicare hmo/ppo", 3.5),
    (re.compile(r"\b(?:part\s+b\s+giveback|giveback\s+benefit|flex\s+card)\b", re.IGNORECASE), "giveback/flex card", 2.5),
    (re.compile(r"\b(?:\$0|zero[- ]dollar|zero)\s+(?:monthly\s+)?premium\b", re.IGNORECASE), "$0 premium", 2.2),
    (re.compile(r"\ball-in-one\s+(?:medicare|plan|coverage)\b", re.IGNORECASE), "all-in-one coverage", 2.0),
    (re.compile(r"\b(?:otc|over-the-counter)\s+(?:allowance|benefit|card|benefits)\b", re.IGNORECASE), "otc benefit", 1.8),
]

MEDICARE_PATTERNS: List[Tuple[re.Pattern, str, float]] = [
    (re.compile(r"\boriginal\s+medicare\b", re.IGNORECASE), "original medicare", 5.0),
    (re.compile(r"\bmedicare\s+supplement(?:al)?\b", re.IGNORECASE), "medicare supplement", 5.0),
    (re.compile(r"\bmedigap\b", re.IGNORECASE), "medigap", 5.0),
    (re.compile(r"\btraditional\s+medicare\b", re.IGNORECASE), "traditional medicare", 4.5),
    (re.compile(r"\b(?:medigap|medicare|supplement)\s+plan\s+[fgna]\b", re.IGNORECASE), "medigap plan letter", 4.0),
    (re.compile(r"\bplan\s+[fgn]\b", re.IGNORECASE), "plan f/g/n", 3.0),
    (re.compile(r"\bmedicare\s+part\s+[abd]\b", re.IGNORECASE), "medicare part a/b/d", 3.5),
    (re.compile(r"\bparts?\s+a\s*(?:&|and)\s*(?:part\s+)?b\b", re.IGNORECASE), "part a and b", 3.5),
    (re.compile(r"\b(?:hospital\s+insurance\s*\(part\s+a\)|medical\s+insurance\s*\(part\s+b\))\b", re.IGNORECASE), "part a/b insurance", 3.5),
    (re.compile(r"\bstand-?alone\s+(?:prescription\s+drug|part\s+d|pdp)\b", re.IGNORECASE), "standalone part d", 3.5),
    (re.compile(r"\bpart\s+d\s+(?:prescription|drug|plan|plans|coverage)\b", re.IGNORECASE), "part d coverage", 3.0),
    (re.compile(r"\bturning\s+65\b", re.IGNORECASE), "turning 65", 2.0),
    (re.compile(r"\bmedicare\s+(?:eligibility|enrollment|card|deductible|coinsurance)\b", re.IGNORECASE), "medicare basics", 2.0),
    (re.compile(r"\bmedicare\s+(?:insurance|coverage|plans?|benefits?|options?)\b", re.IGNORECASE), "medicare general", 1.5),
    # Standalone 'medicare' not followed by 'advantage' or 'part c' (handled separately after masking)
    (re.compile(r"\bmedicare\b(?!\s+(?:advantage|part\s+c)\b)", re.IGNORECASE), "medicare", 1.0),
]

# Curated reference prototypes for TF-IDF cosine similarity
PROTOTYPE_DOCUMENTS: Dict[str, str] = {
    LABEL_MEDICARE_ADVANTAGE: (
        "Medicare Advantage plans Part C MAPD HMO PPO private insurance companies "
        "approved by Medicare bundled all in one hospital medical prescription drug coverage "
        "zero dollar premium $0 monthly premium Part B giveback flex card OTC allowance "
        "dental vision hearing fitness silver sneakers special needs plans D-SNP C-SNP I-SNP "
        "dual eligible annual out of pocket maximum network doctors referrals copays"
    ),
    LABEL_MEDICARE: (
        "Original Medicare Part A hospital insurance Part B medical insurance "
        "Medicare Supplement insurance Medigap Plan G Plan N Plan F standardized policies "
        "Part D standalone prescription drug plan PDP turning 65 initial enrollment period "
        "red white and blue Medicare card see any doctor accepting Medicare nationwide "
        "no network restrictions deductibles coinsurance traditional fee for service Medicare"
    ),
}

TOKEN_REGEX = re.compile(r"[a-z0-9]+(?:[-'][a-z0-9]+)*")


def _tokenize_with_bigrams(text: str) -> List[str]:
    """Tokenize lowercase text into unigrams and bigrams."""
    tokens = TOKEN_REGEX.findall(text.lower())
    if not tokens:
        return []
    bigrams = [f"{tokens[i]} {tokens[i + 1]}" for i in range(len(tokens) - 1)]
    return tokens + bigrams


def _strip_boilerplate(text: str) -> str:
    """Remove standard CMS TPMO disclaimer phrases so they don't skew generic counts."""
    cleaned = text
    for pattern in BOILERPLATE_PATTERNS:
        cleaned = pattern.sub(" ", cleaned)
    return cleaned


def _sublinear_tf(count: int) -> float:
    """Apply BM25/TF-IDF-style sublinear term frequency scaling."""
    if count <= 0:
        return 0.0
    return 1.0 + math.log(count)


def _fuzzy_phrase_spans(text: str, phrase: str, threshold: float = 0.85) -> List[Tuple[int, int]]:
    """Find near-matches of a phrase while retaining spans for signal masking."""
    tokens = list(re.finditer(r"[a-z0-9]+", text, re.IGNORECASE))
    phrase_tokens = phrase.split()
    if not tokens or not phrase_tokens:
        return []

    spans: List[Tuple[int, int]] = []
    window_size = len(phrase_tokens)
    for start in range(len(tokens) - window_size + 1):
        end = start + window_size
        candidate = " ".join(token.group().lower() for token in tokens[start:end])
        if candidate == phrase:
            continue
        if SequenceMatcher(None, phrase, candidate).ratio() >= threshold:
            spans.append((tokens[start].start(), tokens[end - 1].end()))
    return spans


@dataclass
class ClassificationResult:
    """Structured output of website text classification."""

    label: str
    confidence: float
    medicare_score: float
    medicare_advantage_score: float
    tfidf_medicare_similarity: float
    tfidf_medicare_advantage_similarity: float
    matched_medicare_signals: List[str] = field(default_factory=list)
    matched_medicare_advantage_signals: List[str] = field(default_factory=list)
    text_length: int = 0
    method: str = "hybrid_tfidf_weighted_ngram_fuzzy"

    def to_dict(self) -> Dict[str, Any]:
        """Serialize classification result to a JSON-friendly dictionary."""
        return {
            "label": self.label,
            "confidence": round(self.confidence, 4),
            "scores": {
                "medicare": round(self.medicare_score, 4),
                "medicare_advantage": round(self.medicare_advantage_score, 4),
            },
            "tfidf_similarity": {
                "medicare": round(self.tfidf_medicare_similarity, 4),
                "medicare_advantage": round(self.tfidf_medicare_advantage_similarity, 4),
            },
            "matched_signals": {
                "medicare": self.matched_medicare_signals,
                "medicare_advantage": self.matched_medicare_advantage_signals,
            },
            "text_length": self.text_length,
            "method": self.method,
        }


class MedicareTextClassifier:
    """Classifies scraped website text into Medicare or Medicare Advantage."""

    def __init__(self, tfidf_weight: float = 6.0):
        self.tfidf_weight = tfidf_weight
        self._idf, self._prototype_vectors = self._build_prototype_tfidf()

    @staticmethod
    def _build_prototype_tfidf() -> Tuple[Dict[str, float], Dict[str, Dict[str, float]]]:
        doc_tokens = {
            label: _tokenize_with_bigrams(doc)
            for label, doc in PROTOTYPE_DOCUMENTS.items()
        }
        num_docs = len(doc_tokens)
        df: Counter = Counter()
        for tokens in doc_tokens.values():
            df.update(set(tokens))

        idf: Dict[str, float] = {
            term: math.log((num_docs + 1) / (freq + 1)) + 1.0
            for term, freq in df.items()
        }

        vectors: Dict[str, Dict[str, float]] = {}
        for label, tokens in doc_tokens.items():
            tf = Counter(tokens)
            vec = {term: (1.0 + math.log(cnt)) * idf[term] for term, cnt in tf.items()}
            norm = math.sqrt(sum(v * v for v in vec.values())) or 1.0
            vectors[label] = {term: v / norm for term, v in vec.items()}

        return idf, vectors

    def _compute_tfidf_similarities(self, text: str) -> Tuple[float, float]:
        """Compute cosine similarity of text against Medicare and Medicare Advantage prototypes."""
        tokens = _tokenize_with_bigrams(text)
        if not tokens:
            return 0.0, 0.0

        tf = Counter(tokens)
        doc_vec: Dict[str, float] = {}
        for term, cnt in tf.items():
            if term in self._idf:
                doc_vec[term] = (1.0 + math.log(cnt)) * self._idf[term]

        if not doc_vec:
            return 0.0, 0.0

        doc_norm = math.sqrt(sum(v * v for v in doc_vec.values())) or 1.0
        sim_medicare = sum(
            (doc_vec[t] / doc_norm) * self._prototype_vectors[LABEL_MEDICARE].get(t, 0.0)
            for t in doc_vec
        )
        sim_ma = sum(
            (doc_vec[t] / doc_norm) * self._prototype_vectors[LABEL_MEDICARE_ADVANTAGE].get(t, 0.0)
            for t in doc_vec
        )
        return sim_medicare, sim_ma

    @staticmethod
    def _score_section(
        text: str,
        section_weight: float,
    ) -> Tuple[float, float, Dict[str, int], Dict[str, int]]:
        """Score a text section for Medicare and Medicare Advantage phrase signals."""
        if not text:
            return 0.0, 0.0, {}, {}

        cleaned = _strip_boilerplate(text)

        # Detect contrast/negation mentions against Medicare Advantage
        ma_negations = 0
        for neg_pat in MA_NEGATION_PATTERNS:
            matches = neg_pat.findall(cleaned)
            ma_negations += len(matches)
            cleaned = neg_pat.sub(" ", cleaned)

        ma_score = 0.0
        ma_hits: Dict[str, int] = {}

        # Mask exact and fuzzy Medicare Advantage phrases before generic Medicare terms.
        masked_chars = list(cleaned)
        for pattern, signal_name, weight in MEDICARE_ADVANTAGE_PATTERNS:
            matches = pattern.findall(cleaned)
            if matches:
                cnt = len(matches)
                ma_hits[signal_name] = ma_hits.get(signal_name, 0) + cnt
                ma_score += weight * _sublinear_tf(cnt) * section_weight
                if signal_name in ("medicare advantage", "medicare part c"):
                    for match in pattern.finditer(cleaned):
                        masked_chars[match.start():match.end()] = [" "] * (match.end() - match.start())

        masked_for_medicare = "".join(masked_chars)
        for phrase, signal_name, weight, category in FUZZY_PHRASE_SIGNALS:
            if category != "medicare_advantage" or re.search(
                r"\b" + re.escape(phrase) + r"\b", cleaned, re.IGNORECASE
            ):
                continue
            spans = _fuzzy_phrase_spans(cleaned, phrase)
            if not spans:
                continue

            count = len(spans)
            if category == "medicare_advantage":
                ma_hits[signal_name] = ma_hits.get(signal_name, 0) + count
                ma_score += weight * _sublinear_tf(count) * section_weight
                for start, end in spans:
                    masked_chars[start:end] = [" "] * (end - start)
                masked_for_medicare = "".join(masked_chars)

        medicare_score = 0.0
        medicare_hits: Dict[str, int] = {}
        for pattern, signal_name, weight in MEDICARE_PATTERNS:
            matches = pattern.findall(masked_for_medicare)
            if matches:
                cnt = len(matches)
                medicare_hits[signal_name] = medicare_hits.get(signal_name, 0) + cnt
                medicare_score += weight * _sublinear_tf(cnt) * section_weight

        for phrase, signal_name, weight, category in FUZZY_PHRASE_SIGNALS:
            if category != "medicare" or re.search(
                r"\b" + re.escape(phrase) + r"\b", cleaned, re.IGNORECASE
            ):
                continue
            count = len(_fuzzy_phrase_spans(cleaned, phrase))
            if count:
                medicare_hits[signal_name] = medicare_hits.get(signal_name, 0) + count
                medicare_score += weight * _sublinear_tf(count) * section_weight

        if ma_negations > 0:
            # Contrast mentions ("unlike Medicare Advantage") reinforce Original Medicare/Medigap
            medicare_score += 2.0 * _sublinear_tf(ma_negations) * section_weight

        return medicare_score, ma_score, medicare_hits, ma_hits

    @staticmethod
    def _deduplicate_lines(text: str) -> str:
        """Reduce repeated nav/footer boilerplate across crawled subpages while keeping unique text."""
        seen: set = set()
        kept_lines: List[str] = []
        for raw_line in text.splitlines():
            line = raw_line.strip()
            if not line:
                continue
            normalized = re.sub(r"\s+", " ", line.lower())
            if len(normalized) <= 120 and normalized in seen:
                continue
            seen.add(normalized)
            kept_lines.append(line)
        return "\n".join(kept_lines)

    def classify(
        self,
        text: str,
        title: str = "",
        meta_description: str = "",
        headings: Optional[Sequence[str]] = None,
    ) -> ClassificationResult:
        """Classify text into Medicare, Medicare Advantage, Non-Medicare, or Unclassified."""
        raw_text = (text or "").strip()
        title_text = (title or "").strip()
        meta_text = (meta_description or "").strip()
        headings_text = "\n".join(h.strip() for h in (headings or []) if h and h.strip())

        combined_nonempty = "\n".join(part for part in (title_text, meta_text, headings_text, raw_text) if part)
        if not combined_nonempty:
            return ClassificationResult(
                label=LABEL_UNCLASSIFIED,
                confidence=0.0,
                medicare_score=0.0,
                medicare_advantage_score=0.0,
                tfidf_medicare_similarity=0.0,
                tfidf_medicare_advantage_similarity=0.0,
                text_length=0,
            )

        deduped_body = self._deduplicate_lines(raw_text)

        # Score sections with positional weighting
        m_title, ma_title, m_hits_t, ma_hits_t = self._score_section(
            f"{title_text}\n{meta_text}", section_weight=3.0
        )
        m_head, ma_head, m_hits_h, ma_hits_h = self._score_section(
            headings_text, section_weight=2.0
        )
        m_body, ma_body, m_hits_b, ma_hits_b = self._score_section(
            deduped_body, section_weight=1.0
        )

        phrase_medicare = m_title + m_head + m_body
        phrase_ma = ma_title + ma_head + ma_body

        # Aggregate matched signals
        all_m_hits: Counter = Counter(m_hits_t) + Counter(m_hits_h) + Counter(m_hits_b)
        all_ma_hits: Counter = Counter(ma_hits_t) + Counter(ma_hits_h) + Counter(ma_hits_b)

        # Check if any genuine Medicare-domain signal exists at all
        if phrase_medicare <= 0.0 and phrase_ma <= 0.0:
            sim_m, sim_ma = self._compute_tfidf_similarities(combined_nonempty)
            return ClassificationResult(
                label=LABEL_NON_MEDICARE,
                confidence=1.0,
                medicare_score=0.0,
                medicare_advantage_score=0.0,
                tfidf_medicare_similarity=sim_m,
                tfidf_medicare_advantage_similarity=sim_ma,
                text_length=len(raw_text),
            )

        # TF-IDF cosine similarity across deduplicated full text
        tfidf_input = f"{title_text}\n{meta_text}\n{headings_text}\n{deduped_body}"
        sim_medicare, sim_ma = self._compute_tfidf_similarities(tfidf_input)

        total_medicare = phrase_medicare + (self.tfidf_weight * sim_medicare)
        total_ma = phrase_ma + (self.tfidf_weight * sim_ma)

        # Determine final binary classification between Medicare and Medicare Advantage.
        # Note: because Medicare Advantage is a specialized subset of Medicare, a site with
        # strong explicit MA signals (e.g. MA in title/headings or substantial MA phrase score)
        # classifies as Medicare Advantage unless Original Medicare/Medigap strongly dominates.
        strong_ma_in_header = (ma_title + ma_head) >= 5.0
        if strong_ma_in_header and phrase_ma >= 0.45 * phrase_medicare:
            label = LABEL_MEDICARE_ADVANTAGE
        elif total_ma > total_medicare:
            label = LABEL_MEDICARE_ADVANTAGE
        else:
            label = LABEL_MEDICARE

        # Compute calibrated confidence in [0.5, 1.0)
        denom = total_medicare + total_ma
        if denom <= 0:
            confidence = 0.5
        else:
            winner_score = total_ma if label == LABEL_MEDICARE_ADVANTAGE else total_medicare
            margin = abs(total_ma - total_medicare) / denom
            confidence = min(0.99, 0.5 + 0.5 * max(margin, (winner_score / denom) - 0.5))

        return ClassificationResult(
            label=label,
            confidence=confidence,
            medicare_score=total_medicare,
            medicare_advantage_score=total_ma,
            tfidf_medicare_similarity=sim_medicare,
            tfidf_medicare_advantage_similarity=sim_ma,
            matched_medicare_signals=[k for k, _ in all_m_hits.most_common()],
            matched_medicare_advantage_signals=[k for k, _ in all_ma_hits.most_common()],
            text_length=len(raw_text),
        )

    def classify_website_text(
        self,
        website_text: str,
        pages_metadata: Optional[List[Dict[str, Any]]] = None,
    ) -> ClassificationResult:
        """Classify combined multi-page website text plus optional per-page metadata."""
        titles: List[str] = []
        meta_descs: List[str] = []
        headings: List[str] = []

        for page_meta in pages_metadata or []:
            t = (page_meta.get("title") or "").strip()
            if t:
                titles.append(t)
            md = (page_meta.get("meta_description") or "").strip()
            if md:
                meta_descs.append(md)
            for h in page_meta.get("headings") or []:
                if h and str(h).strip():
                    headings.append(str(h).strip())

        return self.classify(
            text=website_text,
            title=" | ".join(dict.fromkeys(titles)),
            meta_description=" | ".join(dict.fromkeys(meta_descs)),
            headings=headings,
        )
