import csv
import json
import tempfile
import unittest
from pathlib import Path

from wdi import ROOT
from wdi.identity_resolution import blocking_experiment


class BlockingExperimentTest(unittest.TestCase):
    def test_both_blockers_score_against_the_same_reference_pairs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            seed, target = root / "seed.jsonl", root / "target.jsonl"
            for path, prefix in ((seed, "a"), (target, "b")):
                rows = [
                    {"source_id": prefix + "1", "name": "Ada Lovelace", "name_variants": [],
                     "orcid": "0000-0001-5109-3700", "works": [{"title": "A study of analytical engines"}]},
                    {"source_id": prefix + "2", "name": "Grace Hopper", "name_variants": [],
                     "orcid": "0000-0002-1825-0097", "works": [{"title": "A study of compiler design"}]},
                ]
                if path == target:
                    rows.extend([
                        {"source_id": "b3", "name": "Bob Example", "name_variants": [],
                         "works": [{"title": "A study of analytical engines"}]},
                        {"source_id": "b4", "name": "Grace", "name_variants": [], "works": []},
                    ])
                path.write_text("".join(json.dumps(row) + "\n" for row in rows))
            report = root / "report"
            blocking_experiment.run(seed, {"dblp": target}, report, ROOT / "config.example.yaml", (2, 5))
            with (report / "comparison.csv").open(newline="") as stream:
                standard, titles, rare_tokens, sorted_neighbourhood = list(csv.DictReader(stream))
            self.assertEqual(standard["blocker"], "StandardBlocker")
            self.assertEqual([row["key_configuration"] for row in (standard, titles, rare_tokens)],
                             ["surname_initial", "names_and_titles", "names_titles_and_rare_tokens"])
            self.assertEqual(sorted_neighbourhood["blocker"], "SortedNeighbourhoodBlocker")
            self.assertEqual(standard["test_known_pairs"], "1")
            self.assertEqual(standard["test_known_pairs"], sorted_neighbourhood["test_known_pairs"])
            self.assertEqual(standard["threshold"], sorted_neighbourhood["threshold"])
            self.assertEqual(standard["threshold"], titles["threshold"])
            self.assertEqual(standard["threshold"], rare_tokens["threshold"])
            self.assertEqual([row["candidate_pairs"] for row in (standard, titles, rare_tokens)], ["2", "3", "4"])
            self.assertEqual(standard["reduction_ratio"], "0.75")
