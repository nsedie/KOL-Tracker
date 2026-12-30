"""Case-insensitive brand matching with word boundaries and Instagram compounds."""
from __future__ import annotations

import re
import unicodedata

# Python leaves vowel signs and other marks out of \w, which would split words in
# Indian scripts. Joiners are invisible spelling variants (common in Telugu and Malayalam).
WORD_MARKS = "".join(chr(c) for c in range(0x0300, 0x0E00) if unicodedata.category(chr(c))[0] == "M")
WORD = rf"[\w{WORD_MARKS}]"
JOINERS = dict.fromkeys((0x200C, 0x200D))

FOUR_WHEELER_CUES = re.compile(
    r"\b(?:car|cars|SUV|SUVs|sedan|hatchback|MPV|crossover|4[- ]?wheeler|four[- ]?wheeler|carnews)\b"
    r"|\b(?:Maruti(?:\s+Suzuki)?|Hyundai|Tata\s+Motors|Kia|Mahindra|Toyota|Renault|Nissan|Skoda|Volkswagen|"
    r"Honda\s+(?:City|Amaze|Elevate|Jazz|Civic|CR-?V|WR-?V|BR-?V|Brio)|"
    r"Suzuki\s+(?:Swift|Baleno|Dzire|Ertiga|Brezza|Victoris|Fronx|Celerio|WagonR|Jimny|Grand\s+Vitara|Ignis|S-Presso|Alto|Ciaz|Invicto|e\s*Vitara))\b"
    r"|#\w*(?:carnews|carcomparison|carreview|suvcomparison|suvdesign|hybridsuv|hatchback|sedan|mpv)\w*",
    re.IGNORECASE,
)
TWO_WHEELER_CUES = re.compile(
    r"\b(?:bike|bikes|motorcycle|motorcycles|motorbike|scooter|scooters|two[- ]?wheeler|2[- ]?wheeler|biker|biking|"
    r"superbike|cruiser|pillion|naked\s*bike|commuter|moped|"
    r"Hero\s+MotoCorp|Royal\s+Enfield|Honda\s+2Wheelers|Honda\s+BigWing|Suzuki\s+2Wheelers|TVS\s+Motor|"
    r"Pulsar|Dominar|Chetak|Avenger|Platina|Apache|Raider|Jupiter|Ntorq|Ronin|Radeon|iQube|"
    r"R15|MT-?\d+|FZ|Aerox|RayZR|Fascino|Xtreme|Xpulse|Splendor|Glamour|Karizma|Mavrick|Vida\s+V[12]|Destini|Xoom|"
    r"Activa|Dio|Shine|Unicorn|Hornet|CBR|CB\d+|Rebel\s*\d+|Access|Burgman|Avenis|Gixxer|V-Strom|Hayabusa|"
    r"Classic\s*\d+|Bullet|Meteor|Hunter\s*\d+|Himalayan|Interceptor|Continental\s*GT|Shotgun\s*650|Guerrilla|Bear\s*650|"
    r"Duke|RC\s*\d+)\b"
    r"|#\w*(?:bike|motorcycle|scooter|twowheeler|pulsar|apache|r15|motorbike|royalenfield|ktm|heromotocorp|tvsapache|bajajpulsar)\w*",
    re.IGNORECASE,
)


def is_four_wheeler_only(text: str) -> bool:
    """Suppress car/SUV-only posts while keeping posts with explicit 2-wheeler context."""
    text = unicodedata.normalize("NFKC", str(text or ""))
    return bool(FOUR_WHEELER_CUES.search(text)) and not bool(TWO_WHEELER_CUES.search(text))


def _forms(keyword: str) -> list[str]:
    normalized = unicodedata.normalize("NFKC", str(keyword).translate(JOINERS)).strip().lstrip("@#")
    words = re.findall(f"{WORD}+", normalized)
    if not words: return []
    joined = " ".join(words)
    collapsed = "".join(words)
    underscored = "_".join(words)
    return list(dict.fromkeys([joined, collapsed, underscored, normalized]))


def _matches_compound_token(compact: str, token: str) -> bool:
    """Match lowercase hashtag/handle compounds like @tvsmotorcompany or #royalenfieldclassic350 safely."""
    collapsed = re.sub(r"[._]+", "", token).casefold()
    if not collapsed or not compact:
        return False
    if compact == "tvs":
        return collapsed.startswith("tvs") and not bool(
            re.match(r"^tvs(?:how|eries|creen|tar|tudio|et)", collapsed)
        )
    if compact == "hero":
        return bool(
            re.match(
                r"^hero(?:motocorp|moto|bike|bikes|xtreme|xpulse|karizma|splendor|glamour|"
                r"passion|destini|pleasure|xoom|zoom|vida|honda|mavrick|premia|hunk|india|\d)",
                collapsed,
            )
        ) or collapsed.endswith(("heromotocorp", "heromoto"))
    if compact == "ktm":
        return collapsed.startswith("ktm")
    if compact == "suzuki" and "marutisuzuki" in collapsed:
        return True
    if len(compact) >= 5 and collapsed.startswith(compact):
        return True
    return False


class KeywordIndex:
    """Reuse the original literal, compound and boundary rules for global exclusions."""

    def __init__(self, keywords: list[str] | tuple[str, ...]):
        self.rules = []
        for original in keywords:
            forms = _forms(original)
            if forms:
                patterns = [re.compile(f"(?<!{WORD}){re.escape(form)}(?!{WORD})", re.IGNORECASE) for form in forms]
                compact = re.sub(r"[\s_]", "", forms[0]).casefold()
                self.rules.append((original, patterns, compact))

    def match(self, text: str) -> list[str]:
        if not self.rules:
            return []
        text = " ".join(unicodedata.normalize("NFKC", str(text or "").translate(JOINERS)).split())
        compounds = re.findall(rf"[#@]([\w.{WORD_MARKS}]+)", text)
        # Expand each tag separately so two unrelated tags can't form a phrase.
        split_compounds = "\n".join(
            re.sub(r"_+", " ", re.sub(r"(?<=[A-Z])(?=[A-Z][a-z])|(?<=[a-z])(?=[A-Z])", " ", token))
            for token in compounds
        )
        expanded_text = f"{text}\n{split_compounds}"
        return [
            str(original) for original, patterns, compact in self.rules
            if any(pattern.search(expanded_text) for pattern in patterns)
            or any(_matches_compound_token(compact, token) for token in compounds)
        ]


def match_keywords(text: str, keywords: list[str] | tuple[str, ...]) -> list[str]:
    """Legacy list matcher. Parent brand evidence is produced by GroupMatcher."""
    return KeywordIndex(keywords).match(text)


def _post_text(post: dict) -> tuple[str, str, str]:
    """Build the same searchable text for initial scans and later filtering."""
    caption = post.get("caption") or ""
    tagged = post.get("tagged_usernames") or []
    if isinstance(tagged, str):
        tagged = [tagged]
    tagged_text = " ".join("@" + str(x).lstrip("@") for x in tagged)
    return caption, tagged_text, f"{caption}\n{tagged_text}"


def is_post_excluded(post: dict, excluded_keywords: list[str] | tuple[str, ...]) -> bool:
    """Check exclusions without repeating the original brand matching."""
    if not excluded_keywords:
        return False
    _, _, combined = _post_text(post)
    return bool(match_keywords(combined, excluded_keywords))


def match_post(
    post: dict,
    keywords: list[str],
    ignore_four_wheeler: bool = True,
    excluded_keywords: list[str] | tuple[str, ...] = (),
) -> tuple[list[str], str]:
    """Match the caption and tagged collaborators, skipping the whole post on any exclusion."""
    caption, tagged_text, combined = _post_text(post)
    if ignore_four_wheeler and is_four_wheeler_only(combined): return [], ""
    matches = match_keywords(combined, keywords)
    if not matches: return [], ""
    if is_post_excluded(post, excluded_keywords):
        return [], ""
    caption_matches = match_keywords(caption, keywords)
    hashtags = " ".join(re.findall(r"#[\w.]+", caption))
    hashtag_matches = match_keywords(hashtags, keywords)
    mention_matches = match_keywords(tagged_text, keywords)
    if caption_matches and set(caption_matches).issubset(set(hashtag_matches)): return matches, "Hashtag"
    return matches, "Caption" if caption_matches else ("Mention" if mention_matches else "Caption")
