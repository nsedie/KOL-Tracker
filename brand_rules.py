"""Versioned brand settings and offline, evidence-preserving post classification.

Only brand_groups is editable. tracked_keywords is a compatibility projection of
the enabled reporting names. Loading previews a migration without writing it.
"""
from __future__ import annotations

import json
import os
import re
import tempfile
import unicodedata
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from uuid import NAMESPACE_URL, uuid4, uuid5

from keyword_matcher import KeywordIndex, TWO_WHEELER_CUES, _matches_compound_token, is_four_wheeler_only


DEFAULT_KEYWORDS = ["Yamaha", "Bajaj", "Hero", "Honda", "KTM India", "Royal Enfield", "Suzuki", "TVS"]
VERSION = 1
TERM_KINDS = ("auto", "brand", "model", "literal", "hashtag", "handle")
_RESERVED = {
    "all brands", "account", "ig username", "total mentions", "total engagement (likes+comments)",
    "platform", "username", "total reactions", "total shares", "total engagement (likes/reactions+comments)",
    "total views", "unique matched posts", "matched posts", "total brand mentions", "metric notes", "hit rate",
}
_DASHES = str.maketrans({dash: "-" for dash in "‐‑‒–—―−﹘﹣－"})
_SEPARATORS = re.compile(r"(?<=\w)[\s_-]+(?=\w)")


def _fold(text: str) -> str:
    return unicodedata.normalize("NFKC", text).casefold().translate(_DASHES)


def _spelling(text: str) -> str:
    return _fold(text).strip().lstrip("#@").strip()


def term_key(text: str) -> str:
    """Equivalent handle, phrase and code spellings have the same owner."""
    return _SEPARATORS.sub("", _spelling(text))


def _check_text(text: str, what: str) -> str:
    if not isinstance(text, str) or not any(c.isalnum() for c in _spelling(text)):
        raise ValueError(f"{what} needs at least one letter or number.")
    if any(ord(c) < 32 for c in text):
        raise ValueError(f"{what} must be on one line without tabs or control characters.")
    return text.strip()


def new_term(text: str, kind: str = "auto") -> dict:
    if kind not in TERM_KINDS:
        raise ValueError(f"Unknown matching type {kind!r}.")
    return {"id": uuid4().hex, "text": _check_text(text, "Keyword"), "enabled": True, "kind": kind}


def new_group(name: str) -> dict:
    name = _check_text(name, "Brand name")
    return {"id": uuid4().hex, "name": name, "enabled": True, "terms": [new_term(name, "brand")]}


def _check_id(record: dict, used: set, label: str) -> None:
    value = record.get("id")
    if not isinstance(value, str) or not value.strip() or value in used:
        raise ValueError(f"{label} needs a unique ID.")
    used.add(value)
    if not isinstance(record.get("enabled"), bool):
        raise ValueError(f"{label} has an invalid enabled setting.")


def validate_groups(groups: list[dict]) -> None:
    """Validate all assignments, including disabled ones, before saving or scanning."""
    if not isinstance(groups, list):
        raise ValueError("Expected a list of brand groups.")
    ids, term_ids, names = set(), set(), set()
    owners = {}
    for group in groups:
        if not isinstance(group, dict) or not isinstance(group.get("terms"), list):
            raise ValueError("Each brand must have a list of keywords.")
        name = _check_text(group.get("name"), "Brand name")
        _check_id(group, ids, name)
        folded = " ".join(_fold(name).split())
        if folded in _RESERVED:
            raise ValueError(f"“{name}” is reserved for reporting. Choose a different brand name.")
        if folded in names:
            raise ValueError(f"A brand named “{name}” already exists.")
        names.add(folded)
        for term in group["terms"]:
            if not isinstance(term, dict) or term.get("kind", "auto") not in TERM_KINDS:
                raise ValueError(f"Invalid keyword or matching type under {name}.")
            text = _check_text(term.get("text"), f"Keyword under {name}")
            key = term_key(text)
            if key in owners:
                owner, spelling = owners[key]
                raise ValueError(f"“{text}” under {name} already belongs to {owner} as “{spelling}”. "
                                 "Remove the duplicate or move the existing keyword.")
            owners[key] = (name, text)
            _check_id(term, term_ids, f"“{text}” under {name}")


def add_terms(groups: list[dict], group_id: str, raw_string: str) -> tuple[int, list[str], list[str]]:
    """Accept a pasted column, a comma-separated list or lines of phrases."""
    target = next((group for group in groups if group["id"] == group_id), None)
    if target is None:
        raise ValueError("Select a brand before adding keywords.")
    owners = {term_key(t["text"]): (g, t["text"]) for g in groups for t in g["terms"]}
    added, duplicates, conflicts = 0, [], []
    for text in (entry.strip() for entry in re.split(r"[,\r\n\t]+", raw_string)):
        if not text:
            continue
        try:
            term = new_term(text)
        except ValueError as error:
            conflicts.append(f"“{text}” skipped. {error}")
            continue
        key = term_key(text)
        if key in owners:
            group, original = owners[key]
            bucket = duplicates if group is target else conflicts
            bucket.append(f"“{text}” already belongs to {group['name']} as “{original}”.")
            continue
        target["terms"].append(term)
        added += 1
        owners[key] = (target, text)
    return added, duplicates, conflicts


def _stable_id(*parts: str) -> str:
    """The same unsaved migration preview must have the same IDs on reload."""
    return uuid5(NAMESPACE_URL, "ig-tracker/" + "/".join(parts)).hex


def _legacy_groups(names: list[str]) -> tuple[list[dict], list[str]]:
    groups, notes = [], []
    has_yamaha = any(term_key(name) == "yamaha" for name in names)
    starters = {"mt15": "MT15", "r2": "R2"}
    for index, name in enumerate(names):
        key = term_key(name)
        if has_yamaha and key in starters:
            continue
        group = new_group(name)
        group["id"] = _stable_id("group", str(index), name)
        if key == "yamaha":
            for code, spelling in starters.items():
                originals = [n for n in names if term_key(n) == code]
                term = new_term(originals[0] if originals else spelling, "model")
                if originals:
                    term["legacy_spellings"] = originals
                    notes.append(f"{', '.join(originals)} → {name} as one keyword.")
                else:
                    notes.append(f"Added {spelling} under {name}.")
                group["terms"].append(term)
        for term in group["terms"]:
            term["id"] = _stable_id(group["id"], term["text"])
        groups.append(group)
    if not has_yamaha:
        notes.append("Yamaha was absent. The optional Yamaha starter set was left out.")
    # Preserve unknown labels, including ambiguous ones, for an explicit decision.
    owners = {}
    for group in groups:
        for term in group["terms"]:
            key = term_key(term["text"])
            if key in owners:
                notes.append(f"Resolve the duplicate keyword under {owners[key]} and {group['name']} before saving.")
            owners[key] = group["name"]
    return groups, notes


def default_groups() -> list[dict]:
    return _legacy_groups(DEFAULT_KEYWORDS)[0]


def _unique_fields(pairs: list[tuple]) -> dict:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("Duplicate keys in settings. Correct the file before saving.")
    return obj


def _read(path: Path) -> dict:
    cfg = json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=_unique_fields)
    if not isinstance(cfg, dict):
        raise ValueError("Expected a settings object in the JSON file.")
    for key in ("excluded_keywords", "tracked_keywords"):
        if key == "tracked_keywords" and "brand_groups" in cfg:
            continue  # Derived field, never a second authority.
        terms = cfg.get(key, [])
        if not isinstance(terms, list) or any(not isinstance(t, str) or not t.strip() for t in terms):
            raise ValueError(f"{key} must be a list of nonempty strings.")
    if not isinstance(cfg.get("two_wheeler_only", True), bool):
        raise ValueError("two_wheeler_only must be true or false.")
    if "brand_groups_version" in cfg or "brand_groups" in cfg:
        version = cfg.get("brand_groups_version")
        if type(version) is not int or version != VERSION or not isinstance(cfg.get("brand_groups"), list):
            raise ValueError("Unsupported brand group version or missing group list. Restore a compatible backup.")
        # Accept the version-1 example format with no explicit term ID.
        for group in cfg["brand_groups"]:
            if isinstance(group, dict) and isinstance(group.get("terms"), list):
                for term in group["terms"]:
                    if isinstance(term, dict) and isinstance(term.get("text"), str):
                        term.setdefault("id", _stable_id(str(group.get("id")), term["text"]))
                        term.setdefault("kind", "auto")
        validate_groups(cfg["brand_groups"])
    return cfg


def _reporting_names(groups: list[dict]) -> list[str]:
    return [group["name"] for group in groups if group["enabled"]]


def load_settings(path: str | Path) -> tuple[dict, list[str]]:
    """Return a draft plus preview notes. A malformed original is never replaced."""
    path = Path(path)
    try:
        cfg = _read(path)
    except FileNotFoundError:
        cfg = {"brand_groups": default_groups(), "brand_groups_version": VERSION}
    notes = []
    if "brand_groups" not in cfg:
        names = cfg.get("tracked_keywords", DEFAULT_KEYWORDS)
        cfg["brand_groups"], changes = _legacy_groups(names)
        cfg["brand_groups_version"] = VERSION
        cfg.setdefault("brand_groups_migration", {"legacy_keywords": names.copy()})
        notes = ["Each other saved name remains a separate brand. Review any standalone models before saving.", *changes]
    cfg["tracked_keywords"] = _reporting_names(cfg["brand_groups"])
    cfg.setdefault("excluded_keywords", [])
    cfg.setdefault("two_wheeler_only", True)
    return cfg, notes


def save_settings(path: str | Path, cfg: dict) -> Path | None:
    """Replace settings atomically. Back up only the legacy JSON before migration."""
    path = Path(path)
    if not isinstance(cfg, dict) or cfg.get("brand_groups_version") != VERSION:
        raise ValueError("Load a compatible settings file before saving.")
    validate_groups(cfg.get("brand_groups"))
    try:
        original = _read(path)
    except FileNotFoundError:
        original = None
    settings = {**(original or {}), **cfg, "tracked_keywords": _reporting_names(cfg["brand_groups"])}
    data = json.dumps(settings, indent=2, ensure_ascii=False, allow_nan=False).encode("utf-8")
    backup = None
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=path.name + ".", suffix=".tmp", delete=False) as tmp:
        temp_path = Path(tmp.name)
    try:
        with temp_path.open("wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        _read(temp_path)  # Includes exclusion, vehicle and version checks on the serialized payload.
        if original is not None and "brand_groups" not in original:
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
            backup = path.with_name(f"{path.stem}.pre-brand-groups-{stamp}{path.suffix}")
            with backup.open("xb") as handle:
                handle.write(path.read_bytes())
                handle.flush()
                os.fsync(handle.fileno())
        os.replace(temp_path, path)
    finally:
        temp_path.unlink(missing_ok=True)
    return backup


# The channel lexer runs before any positive term matching. In particular, the
# end of a URL, the next tag and a second caption fragment cannot finish a code.
_CHANNEL = re.compile(
    r"(?P<url>(?<![\w.+-])(?:(?:[a-z]+://|www\.|(?:[\w-]+\.)+[a-z]{2,}/)\S+"
    r"|[\w.+-]+@[\w.-]+\.[a-z]{2,})|/(?:p|reels?|tv)/\S+)"
    r"|(?P<hashtag>#[\w]+(?:-[\w]+)*)|(?P<mention>@[\w.]+)"
)
_WORD_START = re.compile(r"(?<!\w)\S")
_CODE_BREAK = re.compile(r"(?<=[^\W\d_])(?=\d)|(?<=\d)(?=[^\W\d_])")
_CAMEL = re.compile(r"(?<=[A-Z])(?=[A-Z][a-z])|(?<=[a-z])(?=[A-Z])")
_SEPARATOR_PATTERN = r"[ \t_-]*"


def _term_pattern(text: str, kind: str) -> re.Pattern:
    """Escape all user text. Vary separators only within a configured phrase or code."""
    value = _spelling(text)
    if kind == "literal":
        return re.compile(re.escape(value))
    parts = [part for word in _SEPARATORS.split(value) for part in _CODE_BREAK.split(word)]
    return re.compile(_SEPARATOR_PATTERN.join(re.escape(part) for part in parts))


class _Field:
    """Search folded text, but report offsets and original characters from the input."""

    def __init__(self, text: str):
        self.text = text
        self.folded = _fold(text)
        self._offsets = None
        if len(self.folded) != len(text) or (not text.isascii() and any(map(unicodedata.combining, text))):
            # Compatibility ligatures, case folding (e.g. ß) and composed
            # accents can all change the length of a spelling.
            offsets = []
            start = 0
            for end in range(1, len(text) + 1):
                if end == len(text) or not unicodedata.combining(text[end]):
                    offsets.extend([start] * len(_fold(text[start:end])))
                    start = end
            self._offsets = offsets + [len(text)]

    def span(self, start: int, end: int) -> tuple[int, int]:
        if self._offsets is None:
            return start, end
        return self._offsets[start], self._offsets[end]


@dataclass(frozen=True)
class _Rule:
    id: str
    text: str
    kind: str
    key: str
    brand: bool
    model: bool
    pattern: re.Pattern

    @classmethod
    def compile(cls, term: dict, group_name: str) -> _Rule:
        text, kind = term["text"], term.get("kind", "auto")
        key = term_key(text)
        code = any(c.isdigit() for c in key) and any(c.isalpha() for c in key)
        # Even a long numeric legacy entry must never inherit the brand-prefix
        # heuristic, which would otherwise turn MT150X into a match for MT150.
        brand = (kind == "brand" or (kind == "auto" and key == term_key(group_name))) and not code
        model = kind == "model" or (code and kind != "literal")
        return cls(term["id"], text, kind, key, brand, model, _term_pattern(text, kind))

    def accepts(self, source: str) -> bool:
        if self.kind == "handle":
            return source in ("Mention", "Tagged")
        if self.kind == "hashtag":
            return source == "Hashtag"
        return True


def _tagged_handles(post: dict) -> list[str]:
    # The collector normally merges coauthors into tagged_usernames already.
    names = {}
    creator = str(post.get("username") or "").lstrip("@").casefold()
    for field in ("tagged_usernames", "coauthors"):
        values = post.get(field) or []
        for item in ([values] if isinstance(values, str) else values):
            value = item.get("username") if isinstance(item, dict) else item
            if isinstance(value, str):
                name = value.strip()
                key = name.lstrip("@").casefold()
                if key and key != creator:
                    names.setdefault(key, name)
    return list(names.values())


class GroupMatcher:
    """Compile a detached snapshot once, then reuse it across posts and previews."""

    def __init__(self, groups: list[dict], excluded_keywords=(), ignore_four_wheeler: bool = True):
        validate_groups(groups)
        self._excluded = KeywordIndex(tuple(excluded_keywords))
        self._ignore_cars = ignore_four_wheeler
        self._groups = tuple(
            (group["id"], group["name"], tuple(_Rule.compile(t, group["name"]) for t in group["terms"] if t["enabled"]))
            for group in groups if group["enabled"]
        )
        # Index only the possible start letters. Ordinary caption words don't
        # have to be tested against the entire inventory of models.
        self._index = {}
        self._combined = {}
        self._brands = []
        disabled_names = {
            group["id"]: term["text"] for group in groups for term in group["terms"]
            if not term["enabled"] and term.get("kind", "auto") in ("auto", "brand")
            and term_key(term["text"]).isalpha() and term_key(term["text"]) == term_key(group["name"])
        }
        for group_id, name, rules in self._groups:
            prefixes = {}
            for rule in rules:
                self._index.setdefault(_spelling(rule.text)[0], []).append(rule)
                if rule.brand and rule.key.isalnum():
                    self._brands.append(rule)
                    prefixes[rule.key] = (rule.text, rule)
            # A disabled brand-name term can still delimit an active model.
            # The prefix alone produces no evidence and never credits a brand.
            if group_id in disabled_names:
                prefixes[term_key(name)] = (disabled_names[group_id], None)
            for spelling, brand in prefixes.values():
                prefix = brand.pattern if brand else _term_pattern(spelling, "brand")
                patterns = self._combined.setdefault(_spelling(spelling)[0], [])
                for model in rules:
                    if model.model:
                        pattern = re.compile(f"({prefix.pattern})_?({model.pattern.pattern})(?!\\w)")
                        patterns.append((brand, model, pattern))

    @property
    def names(self) -> list[str]:
        return [name for _, name, _ in self._groups]

    def _search(self, field: _Field, source: str, left: int, right: int, hits: dict) -> None:
        """Search one caption fragment or one complete hashtag/handle."""
        is_token = source != "Caption"
        prefix = 1 if is_token and field.folded[left:left + 1] in ("#", "@") else 0
        offset = left + prefix
        text = field.folded[offset:right]
        if not text:
            return
        found = set()

        def record(rule: _Rule, start: int, end: int) -> None:
            if is_token and rule.id in found:
                return
            found.add(rule.id)
            # Keep the original sigil for complete tokens and the exact matched
            # substring for a brand and model within a compound.
            begin = left if start == 0 and end == len(text) else offset + start
            a, b = field.span(begin, offset + end)
            hits.setdefault(rule.id, []).append({
                "term_id": rule.id, "term": rule.text, "observed": field.text[a:b],
                "source": source, "start": a, "end": b,
            })

        starts = (0,) if is_token else (pos.start() for pos in _WORD_START.finditer(text))
        for start in starts:
            for brand, model, pattern in self._combined.get(text[start], ()):
                match = pattern.match(text, start)
                if match and (not is_token or match.end() == len(text)) and model.accepts(source):
                    if brand is not None:
                        record(brand, *match.span(1))
                    record(model, *match.span(2))
            for rule in self._index.get(text[start], ()):
                if not rule.accepts(source):
                    continue
                match = rule.pattern.fullmatch(text) if is_token else rule.pattern.match(text, start)
                if match and (match.end() == len(text) or not re.match(r"\w", text[match.end()])):
                    record(rule, *match.span())
        if is_token:
            # Preserve the legacy brand-only compound rules (@yamahaindia,
            # #HeroMotoCorp, @ktm_india). Models always require bounded matches.
            a, b = field.span(offset, right)
            expanded = _fold(_CAMEL.sub(" ", field.text[a:b])).replace("_", " ").replace(".", " ")
            for rule in self._brands:
                if rule.id in found:
                    continue
                if _matches_compound_token(rule.key, text) or any(
                    (m := rule.pattern.match(expanded, pos.start())) and
                    (m.end() == len(expanded) or expanded[m.end()] == " ")
                    for pos in _WORD_START.finditer(expanded)
                ):
                    record(rule, 0, len(text))

    def match(self, post: dict) -> dict:
        """Return pre-suppression evidence and both independent suppression reasons."""
        caption = _Field(str(post.get("caption") or ""))
        tags = _tagged_handles(post)
        hits = {}
        cursor = 0
        for token in _CHANNEL.finditer(caption.folded):
            self._search(caption, "Caption", cursor, token.start(), hits)
            if token.lastgroup != "url":
                source = "Hashtag" if token.lastgroup == "hashtag" else "Mention"
                end = token.end()
                while caption.folded[end - 1] == ".":
                    end -= 1
                self._search(caption, source, token.start(), end, hits)
            cursor = token.end()
        self._search(caption, "Caption", cursor, len(caption.folded), hits)
        for name in tags:
            tag = _Field(name)
            self._search(tag, "Tagged", 0, len(tag.folded), hits)

        matches, flags = [], []
        motorcycle = False
        for group_id, name, rules in self._groups:
            matched = [rule for rule in rules if rule.id in hits]
            if not matched:
                continue
            evidence = [entry for rule in matched for entry in hits[rule.id]]
            matches.append({
                "brand_id": group_id, "brand_name": name,
                "matched_terms": [rule.text for rule in matched], "evidence": evidence,
                "match_context": ", ".join(dict.fromkeys(e["source"] for e in evidence)),
            })
            if all(rule.model and len(rule.key) <= 3 for rule in matched):
                warning = f"Ambiguous term for {name} ({', '.join(rule.text for rule in matched)}). Check the context."
                matches[-1]["review_flags"] = [warning]
                flags.append(warning)
            # Extend the existing motorcycle vocabulary to separator variants
            # such as MT–15. Neither generic custom keywords nor R2 are cues.
            if any(rule.model and TWO_WHEELER_CUES.fullmatch(rule.key) for rule in matched):
                motorcycle = True
        if len(matches) >= 4:
            flags.append("Several brands mentioned. Check whether the post is a list or comparison.")
        combined = caption.text + "\n" + " ".join("@" + name.lstrip("@") for name in tags)
        return {
            "brand_matches": matches,
            "review_flags": flags,
            "excluded_terms": self._excluded.match(combined),
            "car_only": self._ignore_cars and not motorcycle and is_four_wheeler_only(combined),
        }
