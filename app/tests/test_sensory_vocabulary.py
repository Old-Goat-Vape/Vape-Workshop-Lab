"""Regression coverage for the evolving Sensory Lab beta vocabulary."""
import unittest
import json

from services import sensory_profile_service as sensory
from services import sensory_vocabulary as vocab


class SensoryVocabularyTests(unittest.TestCase):
    def test_unique_ids_and_valid_acyclic_parents(self):
        ids = [key for key, _, _, _ in vocab.NODES]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(len(vocab.FAMILIES), 15)
        for key in ids:
            visited = {key}
            parent = vocab.PARENTS.get(key)
            while parent is not None:
                self.assertIn(parent, vocab.LABELS)
                self.assertNotIn(parent, visited)
                visited.add(parent)
                parent = vocab.PARENTS.get(parent)
        self.assertEqual(len(vocab.WHEEL_SECTORS), len(vocab.FAMILIES))

    def test_legacy_ids_keep_original_labels(self):
        for key, label in sensory.LEGACY_LABELS.items():
            self.assertEqual(sensory.DESCRIPTOR_LABELS[key], label)
            self.assertEqual(sensory.descriptor_labels({"version": 1, "descriptor_ids": [key]}), [label])
            self.assertTrue(key in vocab.LABELS or key in sensory.LEGACY_ONLY)

    def test_vegetal_independent_and_nested_notes_keep_stable_ids(self):
        self.assertIn(("savoury_earthy.vegetal", "Vegetal"), vocab.CHILDREN[None])
        _, payload = sensory.parse({
            "descriptor_ids": ["savoury_earthy.vegetal", "vegetal.dried.hay", "fruit.citrus.lemon"],
            "tartness": "0",
        })
        result = json.loads(payload)
        self.assertEqual(result["version"], vocab.VOCABULARY_VERSION)
        self.assertEqual(set(result["descriptor_ids"]), {"vegetal.dried.hay", "fruit.citrus.lemon"})
        self.assertEqual(result["tartness"], 0)
        self.assertNotIn("sweetness", result)
        self.assertEqual(set(sensory.descriptor_labels(result)), {"Hay", "Lemon"})

    def test_legacy_broad_terms_can_be_saved_without_reclassification(self):
        _, payload = sensory.parse({"descriptor_ids": ["savoury_earthy", "savoury_earthy.vegetal"]})
        self.assertEqual(set(json.loads(payload)["descriptor_ids"]),
                         {"savoury_earthy", "savoury_earthy.vegetal"})

    def test_relocated_coffee_uses_explicit_parent_not_id_prefix(self):
        _, payload = sensory.parse({"descriptor_ids": ["drinks", "cocoa_roast.coffee"]})
        self.assertEqual(json.loads(payload)["descriptor_ids"], ["cocoa_roast.coffee"])

    def test_unknown_id_still_rejected(self):
        with self.assertRaises(ValueError):
            sensory.parse({"descriptor_ids": ["not-a-valid-id"]})
