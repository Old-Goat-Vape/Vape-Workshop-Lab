"""Shared modifiers belong to individual observations, not to flavour families."""
import json
import unittest
from werkzeug.datastructures import MultiDict
from services import sensory_profile_service as sensory
from services import sensory_vocabulary as vocab

WILD = "fruit.berry.strawberry.wild"
BLUE = "fruit.berry.blueberry"

class SensoryModifierTests(unittest.TestCase):
    def parse_details(self, details, ids=(WILD, BLUE)):
        form = MultiDict([("descriptor_ids", key) for key in ids] +
                         [("descriptor_details_json", json.dumps(details)), ("sweetness", "0")])
        return json.loads(sensory.parse(form)[1])

    def test_shared_modifiers_remain_independent_per_note(self):
        data = self.parse_details({WILD: {"intensity": 5, "modifier_ids": ["jammy", "ripe", "jammy"]},
                                   BLUE: {"intensity": 2, "modifier_ids": ["jammy", "fresh"]}})
        self.assertEqual(data["sweetness"], 0)
        self.assertEqual(data["descriptor_details"][WILD]["intensity"], 5)
        self.assertEqual(data["descriptor_details"][BLUE]["intensity"], 2)
        self.assertEqual(set(data["descriptor_details"][WILD]["modifier_ids"]), {"jammy", "ripe"})
        self.assertEqual(set(data["descriptor_details"][BLUE]["modifier_ids"]), {"jammy", "fresh"})
        self.assertIn("Jammy", sensory.private_descriptor_details(data)[0])
        self.assertNotIn("Jammy", sensory.descriptor_labels(data))

    def test_unselected_details_are_removed_and_old_records_still_read(self):
        data = self.parse_details({WILD: {"modifier_ids": ["jammy"]}}, ids=(BLUE,))
        self.assertNotIn("descriptor_details", data)
        self.assertEqual(sensory.descriptor_labels({"version": 2, "descriptor_ids": ["fruit.berry.strawberry"]}), ["Strawberry"])
        self.assertEqual(sensory.private_descriptor_details({"descriptor_ids": [BLUE]}), [])

    def test_invalid_details_are_rejected(self):
        for detail in ({"intensity": 0}, {"intensity": 6}, {"intensity": True},
                       {"modifier_ids": ["not-a-modifier"]}, {"modifier_ids": "jammy"}):
            with self.subTest(detail=detail), self.assertRaises(ValueError):
                self.parse_details({WILD: detail})

    def test_broad_descriptor_with_own_details_is_not_suppressed(self):
        data = self.parse_details({"fruit": {"modifier_ids": ["fresh"]}}, ids=("fruit", WILD))
        self.assertEqual(set(data["descriptor_ids"]), {"fruit", WILD})
        self.assertEqual(vocab.PARENTS[WILD], "fruit.berry.strawberry")

    def test_valid_details_survive_form_validation_error(self):
        form = MultiDict([("descriptor_ids", WILD),
                         ("descriptor_details_json", json.dumps({WILD: {"modifier_ids": ["jammy"]}})),
                         ("sweetness", "invalid")])
        with self.assertRaises(ValueError):
            sensory.parse(form)
        self.assertEqual(sensory.form_values(form)["descriptor_details"][WILD]["modifier_ids"], ["jammy"])
