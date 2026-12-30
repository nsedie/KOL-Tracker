"""Offline brand-rule acceptance and migration tests. Never open real settings."""
import json
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from brand_rules import (
    DEFAULT_KEYWORDS, GroupMatcher, add_terms, default_groups, load_settings, new_group,
    new_term, save_settings, term_key, validate_groups,
)
from keyword_matcher import is_post_excluded


def fixture_groups():
    groups = []
    for name, terms in (
        ("Yamaha", "MT15, R2"), ("KTM", "KTM India, Duke 200"),
        ("TVS", "Apache RTR 125"), ("Hero", "Xpulse 450"), ("Royal Enfield", ""),
    ):
        group = new_group(name)
        groups.append(group)
        add_terms(groups, group["id"], terms)
    return groups


def credits(decision):
    if decision["excluded_terms"] or decision["car_only"]:
        return {}
    return {brand["brand_name"]: brand["matched_terms"] for brand in decision["brand_matches"]}


class BrandMatcherTests(unittest.TestCase):
    def setUp(self):
        self.groups = fixture_groups()
        self.matcher = GroupMatcher(self.groups)

    def test_acceptance_matrix(self):
        for caption, expected in [
            ("mt15", {"Yamaha": ["MT15"]}),
            ("r2", {"Yamaha": ["R2"]}),
            ("MT-15 V2 ka mileage kitna hai?", {"Yamaha": ["MT15"]}),
            ("MT_15, mt 15, MT–15, #MT15", {"Yamaha": ["MT15"]}),
            ("R2 vs MT15", {"Yamaha": ["MT15", "R2"]}),
            ("MT15 vs R2, which one would you buy?", {"Yamaha": ["MT15", "R2"]}),
            ("YAMAHA Yamaha #YamahaR2 #MT15", {"Yamaha": ["Yamaha", "MT15", "R2"]}),
            ("#YamahaMT15", {"Yamaha": ["Yamaha", "MT15"]}),
            ("YamahaMT15", {"Yamaha": ["Yamaha", "MT15"]}),
            ("YamahaR2", {"Yamaha": ["Yamaha", "R2"]}),
            ("#YamahaR2", {"Yamaha": ["Yamaha", "R2"]}),
            ("R2 vs Duke 200", {"Yamaha": ["R2"], "KTM": ["Duke 200"]}),
            ("MT15 vs Apache RTR 125 vs Xpulse 450", {
                "Yamaha": ["MT15"], "TVS": ["Apache RTR 125"], "Hero": ["Xpulse 450"],
            }),
            ("Royal Enfield and Meteor", {"Royal Enfield": ["Royal Enfield"]}),
            ("R20 R25 CR2 R200 R2D2 R2M #R2M MT150 SMT15 MT15X", {}),
            ("#MT15V2 #R15M @SMT15 @rand.r2 @not_mt15", {}),
            ("#R #2 @MT @15 R. 2 MT! 15 Duke. 200", {}),
            ("https://example.test/R2 www.example.test/#MT15 /p/R2/ instagram.com/reel/MT15/", {}),
            ("", {}),
        ]:
            with self.subTest(caption=caption):
                self.assertEqual(credits(self.matcher.match({"caption": caption})), expected)
        self.assertEqual(credits(self.matcher.match({"username": "Yamaha", "caption": None})), {})

    def test_variants_and_short_ambiguous_term(self):
        for caption in ("R2", "r2", "R-2", "#R2", "R2 review", "R2 ka mileage kaisa hai?"):
            with self.subTest(caption=caption):
                decision = self.matcher.match({"caption": caption})
                self.assertEqual(credits(decision), {"Yamaha": ["R2"]})
                self.assertIn("Ambiguous term", decision["review_flags"][0])
        for caption in ("MT15", "MT 15", "MT-15", "MT_15", "mt15", "MT–15", "#MT15", "#MT_15"):
            self.assertEqual(credits(self.matcher.match({"caption": caption})), {"Yamaha": ["MT15"]})
        add_terms(self.groups, self.groups[0]["id"], "R2M, R15, MT15V2")
        matcher = GroupMatcher(self.groups)
        self.assertEqual(credits(matcher.match({"caption": "R2M"})), {"Yamaha": ["R2M"]})
        self.assertEqual(credits(matcher.match({"caption": "#MT15V2 #R15M"})), {"Yamaha": ["MT15V2"]})
        self.assertEqual(credits(matcher.match({"caption": "#MT15V23 #R2M4"})), {})

    def test_standalone_and_moved_models_never_use_brand_prefix_expansion(self):
        yamaha = new_group("Yamaha")
        models = [new_group(text) for text in ("R2", "MT15", "MT150", "R2M")]
        standalone = GroupMatcher(models)
        for group in models:
            yamaha["terms"].extend(group["terms"])
        moved = GroupMatcher([yamaha])
        for matcher in (standalone, moved):
            for invalid in ("#MT150A", "#MT15Review", "@R2Daily", "#R2R2", "#R2MReview", "R2D2"):
                with self.subTest(invalid=invalid):
                    self.assertEqual(credits(matcher.match({"caption": invalid})), {})
        self.assertEqual(credits(standalone.match({"caption": "#MT150"})), {"MT150": ["MT150"]})
        self.assertEqual(credits(moved.match({"caption": "YamahaR2M"})), {"Yamaha": ["Yamaha", "R2M"]})

    def test_original_spans_and_per_brand_channels(self):
        caption = "Yamaha MT-15 vs R2 and KTM Duke 200 #MT15"
        decision = self.matcher.match({"caption": caption})
        self.assertEqual(credits(decision), {"Yamaha": ["Yamaha", "MT15", "R2"], "KTM": ["KTM", "Duke 200"]})
        yamaha, ktm = decision["brand_matches"]
        self.assertEqual(ktm["match_context"], "Caption")
        self.assertEqual(yamaha["match_context"], "Caption, Hashtag")
        self.assertEqual([(e["observed"], e["source"]) for e in yamaha["evidence"] if e["term"] == "MT15"],
                         [("MT-15", "Caption"), ("#MT15", "Hashtag")])
        for brand in decision["brand_matches"]:
            for e in brand["evidence"]:
                self.assertEqual(e["observed"], caption[e["start"]:e["end"]])
        caption = "MT_15, mt 15, MT–15, #MT15"
        result = self.matcher.match({"caption": caption})
        self.assertEqual([e["observed"] for e in result["brand_matches"][0]["evidence"]], caption.split(", "))

    def test_unicode_and_literal_punctuation(self):
        add_terms(self.groups, self.groups[0]["id"], "Ténéré 4, Straße, A+B, X[23], Alpha.Beta")
        matcher = GroupMatcher(self.groups)
        caption = "Straße, ＭＴ－１５, Te\u0301ne\u0301re\u0301 4, #MT_15"
        result = matcher.match({"caption": caption})
        self.assertEqual(credits(result), {"Yamaha": ["MT15", "Ténéré 4", "Straße"]})
        self.assertCountEqual([e["observed"] for e in result["brand_matches"][0]["evidence"]], caption.split(", "))
        self.assertEqual(credits(matcher.match({"caption": "AAB X2 AlphaZBeta"})), {})
        self.assertEqual(credits(matcher.match({"caption": "A+B X[23] Alpha.Beta"})),
                         {"Yamaha": ["A+B", "X[23]", "Alpha.Beta"]})
        # A casefold expansion and a combining mark cancel out in the total length.
        decision = matcher.match({"caption": "Straße Ｍｔ１５ e\u0301"})
        self.assertEqual(decision["brand_matches"][0]["evidence"][0]["observed"], "Ｍｔ１５")

    def test_indian_scripts_in_captions_and_hashtags(self):
        group = new_group("Security")
        group["terms"] = []
        add_terms([group], group["id"], "साइबर सुरक्षा, डेटा चोर, సైబర్ నేరం, சைபர் குற்றம், তথ্য ফাঁস, سائبر حملہ")
        group["terms"].append(new_term("साइबर", "brand"))
        matcher = GroupMatcher([group])
        for caption, term, observed in (
            ("बैंक में साइबर सुरक्षा जरूरी", "साइबर सुरक्षा", "साइबर सुरक्षा"),
            ("बैंक #साइबरसुरक्षा अभियान", "साइबर सुरक्षा", "#साइबरसुरक्षा"),
            ("#साइबर_सुरक्षा", "साइबर सुरक्षा", "#साइबर_सुरक्षा"),
            ("आज साइबर-सुरक्षा", "साइबर सुरक्षा", "साइबर-सुरक्षा"),
            ("#साइबरजागरूकता", "साइबर", "#साइबरजागरूकता"),
            ("సైబర్\u200c నేరం జరిగింది", "సైబర్ నేరం", "సైబర్\u200c నేరం"),
            ("#சைபர்குற்றம்", "சைபர் குற்றம்", "#சைபர்குற்றம்"),
            ("ব্যাংকের তথ্য ফাঁস!", "তথ্য ফাঁস", "তথ্য ফাঁস"),
            ("بینک پر سائبر حملہ", "سائبر حملہ", "سائبر حملہ"),
        ):
            with self.subTest(caption=caption):
                evidence = matcher.match({"caption": caption})["brand_matches"][0]["evidence"]
                self.assertIn((term, observed), [(e["term"], e["observed"]) for e in evidence])
        # A vowel sign continues the word, so this is a different, unlisted word.
        self.assertEqual(matcher.match({"caption": "डेटा चोरी"})["brand_matches"], [])
        self.assertEqual(term_key("डेटा-लीक"), term_key("डेटा लीक"))

    def test_independent_mentions_handles_and_tags(self):
        for post in ({"caption": "R", "tagged_usernames": "2"}, {"tagged_usernames": ["R", "2"]},
                     {"caption": "R #2"}, {"caption": "#R @2"}, {"caption": "Duke #200"}):
            self.assertEqual(credits(self.matcher.match(post)), {})
        decision = self.matcher.match({"caption": "Just a weekend ride", "tagged_usernames": ["yamahaindia"]})
        self.assertEqual(credits(decision), {"Yamaha": ["Yamaha"]})
        decision = self.matcher.match({"caption": "#MT15 @HeroMotoCorp", "tagged_usernames": ["ktm"]})
        self.assertEqual([(b["brand_name"], b["match_context"]) for b in decision["brand_matches"]],
                         [("Yamaha", "Hashtag"), ("KTM", "Tagged"), ("Hero", "Mention")])
        self.assertEqual(credits(self.matcher.match({"username": "KTM", "coauthors": ["KTM", "yamahaindia"]})),
                         {"Yamaha": ["Yamaha"]})

    def test_optional_matching_types_and_disabled_name(self):
        group = self.groups[0]
        group["terms"][0]["enabled"] = False
        group["terms"].extend([new_term("ydealer", "handle"), new_term("ycampaign", "hashtag"),
                               new_term("Y-11", "literal")])
        matcher = GroupMatcher(self.groups)
        self.assertEqual(credits(matcher.match({"caption": "Yamaha ydealer ycampaign Y11"})), {})
        self.assertEqual(credits(matcher.match({"caption": "Yamaha R2 @ydealer #ycampaign Y-11"})),
                         {"Yamaha": ["R2", "ydealer", "ycampaign", "Y-11"]})
        for caption, expected in [("#YamahaR2", ["R2"]), ("yAmAhAmT15", ["MT15"])]:
            decision = matcher.match({"caption": caption})
            self.assertEqual(credits(decision), {"Yamaha": expected})
            self.assertEqual([e["term"] for e in decision["brand_matches"][0]["evidence"]], expected)
        self.assertEqual(credits(matcher.match({"caption": "#YamahaR2M #YamahaMT15V2"})), {})

    def test_snapshot_disabled_and_empty(self):
        group = self.groups[0]
        group["terms"][1]["enabled"] = False
        matcher = GroupMatcher(self.groups)
        self.assertEqual(credits(matcher.match({"caption": "MT15"})), {})
        self.assertEqual(credits(matcher.match({"caption": "Yamaha MT15"})), {"Yamaha": ["Yamaha"]})
        group["enabled"] = False
        inactive = GroupMatcher(self.groups)
        self.assertEqual(credits(inactive.match({"caption": "MT15 Yamaha R2"})), {})
        self.assertNotIn("Yamaha", inactive.names)
        group.update(enabled=True, terms=[], name="Renamed")
        self.assertEqual(credits(GroupMatcher(self.groups).match({"caption": "Renamed"})), {})
        self.assertEqual(credits(self.matcher.match({"caption": "MT15 R2 Yamaha"})),
                         {"Yamaha": ["Yamaha", "MT15", "R2"]})
        self.assertEqual(self.matcher.names, ["Yamaha", "KTM", "TVS", "Hero", "Royal Enfield"])

    def test_legacy_defaults_and_brand_handles(self):
        matcher = GroupMatcher(default_groups())
        expected = ["Yamaha", "Bajaj", "Hero", "Honda", "KTM India", "Royal Enfield", "Suzuki", "TVS"]
        self.assertEqual(DEFAULT_KEYWORDS, expected)
        for brand in expected:
            self.assertEqual(credits(matcher.match({"caption": brand})), {brand: [brand]})
        caption = ("@tvsmotorcompany @suzuki2wheelers @yamaharacingcomofficial @honda2wheelerin "
                   "#bajajdominar @ktm_india #royalenfieldclassic350 #herobike")
        self.assertEqual(list(credits(matcher.match({"caption": caption}))), expected)
        self.assertEqual(credits(matcher.match({"caption": "superhero #tvseries @heroic #tvshow"})), {})
        self.assertTrue(matcher.match({"caption": "Yamaha Bajaj Hero Honda"})["review_flags"])

    def test_exclusion_whole_post_and_no_model_expansion(self):
        exclusions = ["paid partnership", "MT15", "other_partner"]
        matcher = GroupMatcher(self.groups, exclusions)
        exclusions.clear()
        post = {"caption": "MT15 paid partnership vs Duke 200"}
        decision = matcher.match(post)
        self.assertEqual(decision["excluded_terms"], ["paid partnership", "MT15"])
        self.assertEqual(credits(decision), {})
        self.assertEqual(credits(self.matcher.match(post)), {"Yamaha": ["MT15"], "KTM": ["Duke 200"]})
        self.assertEqual(credits(matcher.match({"caption": "MT–15"})), {"Yamaha": ["MT15"]})
        self.assertEqual(credits(matcher.match({"caption": "R2", "tagged_usernames": "other_partner"})), {})
        terms = ["paid partnership", "giveaway", "MT15", "Royal Enfield"]
        matcher = GroupMatcher(self.groups, terms)
        for post in ({"caption": "Yamaha #giveaways"}, {"caption": "MT–15"},
                     {"caption": "#paid #partnership"}, {"caption": "Paid\nPartnership"},
                     {"caption": "R2", "tagged_usernames": ["@royalenfield"]}):
            self.assertEqual(bool(matcher.match(post)["excluded_terms"]), is_post_excluded(post, terms))

    def test_exclusions_in_indian_scripts(self):
        matcher = GroupMatcher([new_group("Bank")], ["OTP", "otp fraud", "ओटीपी", "ஓடிபி", "ఓటీపీ"])
        for caption, excluded in (
            ("Bank ओटीपी साझा न करें", True), ("Bank #ओटीपीफ्रॉड", True), ("Bank ఓటీ\u200cపీ", True),
            ("Bank #OTPFraud", True), ("Bank #otpfraud", True), ("Bank robotpark", False),
            ("Bank ஓட பார்க்க", False), ("Bank ओट पार", False),
        ):
            with self.subTest(caption=caption):
                self.assertEqual(bool(matcher.match({"caption": caption})["excluded_terms"]), excluded)

    def test_vehicle_context_is_independent_of_generic_brand_hits(self):
        matcher = GroupMatcher(default_groups())
        for caption in ("Maruti Suzuki SUV", "Honda City vs R2", "Honda City vs Yamaha"):
            self.assertTrue(matcher.match({"caption": caption})["car_only"])
        for caption in ("Honda City vs MT–15", "Honda City vs MT15 bike running costs", "R2", "MT15"):
            self.assertFalse(matcher.match({"caption": caption})["car_only"])
        self.assertEqual(credits(matcher.match({"caption": "HoNdA City vs MT-15 biKe RUNNING costs"})),
                         {"Yamaha": ["MT15"], "Honda": ["Honda"]})
        self.assertEqual(credits(GroupMatcher(default_groups(), ignore_four_wheeler=False).match(
            {"caption": "Maruti Suzuki SUV"})), {"Suzuki": ["Suzuki"]})


class BrandSettingsTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "config.json"

    def legacy(self, names):
        payload = {"tracked_keywords": names, "excluded_keywords": ["giveaway"],
                   "two_wheeler_only": False, "custom": {"preserve": [1, 2]}}
        self.path.write_text(json.dumps(payload), encoding="utf-8")
        return self.path.read_bytes()

    def test_fresh_and_deliberately_empty_settings(self):
        fresh, notes = load_settings(self.path)
        self.assertEqual(notes, [])
        self.assertEqual(fresh["tracked_keywords"], DEFAULT_KEYWORDS)
        self.assertEqual(fresh["brand_groups"], default_groups())
        self.assertIsNone(save_settings(self.path, fresh))
        self.legacy([])
        cfg, _ = load_settings(self.path)
        self.assertEqual(cfg["brand_groups"], [])
        self.assertEqual(cfg["tracked_keywords"], [])
        save_settings(self.path, cfg)
        self.assertEqual(load_settings(self.path), (cfg, []))

    def test_migration_preview_backup_and_restart(self):
        names = ["Custom Brand", "MT-15", "Yamaha", "MT 15", "MT15", "R2", "KTM India", "Other"]
        original = self.legacy(names)
        cfg, notes = load_settings(self.path)
        self.assertTrue(notes)
        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])
        self.assertEqual(load_settings(self.path), (cfg, notes))
        self.assertEqual(cfg["tracked_keywords"], ["Custom Brand", "Yamaha", "KTM India", "Other"])
        group = cfg["brand_groups"][1]
        self.assertEqual([term_key(t["text"]) for t in group["terms"]], ["yamaha", "mt15", "r2"])
        self.assertEqual(group["terms"][1]["legacy_spellings"], ["MT-15", "MT 15", "MT15"])
        self.assertEqual(cfg["brand_groups_migration"]["legacy_keywords"], names)
        backup = save_settings(self.path, cfg)
        self.assertEqual(backup.read_bytes(), original)
        self.assertEqual(load_settings(self.path), (cfg, []))
        group["terms"][1]["enabled"] = False
        group["terms"].pop()
        group["name"] = "Renamed Yamaha"
        self.assertIsNone(save_settings(self.path, cfg))
        updated, notes = load_settings(self.path)
        self.assertFalse(notes)
        self.assertEqual(updated["brand_groups"][1], group)
        self.assertEqual(updated["tracked_keywords"][1], "Renamed Yamaha")
        self.assertEqual(updated["excluded_keywords"], ["giveaway"])
        self.assertFalse(updated["two_wheeler_only"])
        self.assertEqual(updated["custom"], {"preserve": [1, 2]})
        self.assertEqual(list(self.path.parent.glob("config.pre-brand-groups-*.json")), [backup])

    def test_no_yamaha_and_unresolved_legacy_conflict(self):
        names = ["KTM India", "R2", "Mystery Brand", "MysteryBrand"]
        original = self.legacy(names)
        cfg, notes = load_settings(self.path)
        self.assertEqual(cfg["tracked_keywords"], names)
        self.assertTrue(any("Mystery Brand" in line and "MysteryBrand" in line for line in notes))
        with self.assertRaisesRegex(ValueError, "Mystery Brand"):
            save_settings(self.path, cfg)
        self.assertEqual(self.path.read_bytes(), original)
        cfg["brand_groups"].pop()
        save_settings(self.path, cfg)
        self.assertEqual(load_settings(self.path)[0]["tracked_keywords"], names[:-1])

    def test_malformed_files_and_failed_save_leave_original_safe(self):
        good, _ = load_settings(self.path)
        for broken in ('{"tracked_keywords":', '[]', '{"tracked_keywords":null}', '{"excluded_keywords":"x"}',
                       '{"brand_groups":[]}', '{"brand_groups_version":2}', '{"a":1,"a":2}'):
            self.path.write_text(broken, encoding="utf-8")
            with self.assertRaises(ValueError):
                load_settings(self.path)
            with self.assertRaises(ValueError):
                save_settings(self.path, good)
            self.assertEqual(self.path.read_text(encoding="utf-8"), broken)
        original = self.legacy(["Yamaha"])
        cfg, _ = load_settings(self.path)
        with patch("brand_rules.os.replace", side_effect=OSError("failed replacement")):
            with self.assertRaises(OSError):
                save_settings(self.path, cfg)
        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(list(self.path.parent.glob("*.tmp")), [])

    def test_bulk_equivalence_ownership_and_move(self):
        groups = [new_group("Yamaha"), new_group("KTM India")]
        yamaha, ktm = groups
        added, duplicates, conflicts = add_terms(groups, yamaha["id"], "MT15, mt-15, MT 15")
        self.assertEqual((added, len(duplicates), conflicts), (1, 2, []))
        self.assertIn("Yamaha", duplicates[0])
        self.assertEqual(add_terms(groups, yamaha["id"], "R2\r\n R2M\n\t \t"), (2, [], []))
        yamaha["terms"][1]["enabled"] = False
        before = deepcopy(groups)
        added, duplicates, conflicts = add_terms(groups, ktm["id"], " #ＭＴ–１５ ")
        self.assertEqual((added, duplicates, len(conflicts)), (0, [], 1))
        self.assertIn("Yamaha", conflicts[0])
        self.assertEqual(before, groups)
        ktm["terms"].append(yamaha["terms"].pop(1))
        validate_groups(groups)
        ktm["terms"][-1]["enabled"] = True
        self.assertEqual(credits(GroupMatcher(groups).match({"caption": "mt-15"})), {"KTM India": ["MT15"]})

    def test_invalid_drafts(self):
        for text in ("", "   ", "#", "\n", "@@", "*"):
            with self.assertRaises(ValueError):
                new_term(text)
        for name in ("Total Mentions", "account", "All Brands", "Unique Matched Posts"):
            with self.assertRaises(ValueError):
                validate_groups([new_group(name)])
        group = new_group("Yamaha")
        group["enabled"] = False
        group["terms"].append(new_term("YAMAHA"))
        with self.assertRaisesRegex(ValueError, "Yamaha"):
            validate_groups([group])
        group["terms"][1].update(text="MT15", id=group["terms"][0]["id"])
        with self.assertRaisesRegex(ValueError, "ID"):
            validate_groups([group])
