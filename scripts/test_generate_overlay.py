"""Run with python -m unittest discover -s scripts -p test_generate_overlay.py."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import generate_overlay as overlay


def spec(**schemas):
    return {"components": {"schemas": schemas}}


class OverlayTests(unittest.TestCase):
    def test_existing_response_names_and_collisions(self):
        data = spec(Customer={}, CustomerResponse={}, InvoiceResponse={}, **{"dto.PlanResponse": {}})
        actions = overlay.build_actions(data)
        self.assertEqual([a["update"]["x-speakeasy-name-override"] for a in actions], ["PlanResponse"])
        names = [a["update"]["x-speakeasy-name-override"]
                 for a in overlay.build_actions(data, rename_entities=True)]
        self.assertEqual(names, ["Invoice", "Plan"])
        self.assertEqual(overlay.build_actions(spec(**{"dto.A": {}, "A": {}})), [])

    def test_nested_schema_targets_and_enum_preservation(self):
        fields = {
            "created_at": {"type": "string"},
            "due_date": {"type": "string", "format": "date"},
            "start_time": {"type": "string", "pattern": ".*"},
            "cancel_at": {"type": "string", "enum": ["never"]},
            "fixed_at": {"type": "string", "const": "never"},
        }
        data = spec(A={"properties": {"lines": {
            "items": {"oneOf": [{"properties": fields}]},
        }}})
        self.assertEqual(overlay.build_actions(data), [{
            "target": '$.components.schemas["A"].properties["lines"].items.oneOf[0].properties["created_at"]',
            "update": {"format": "date-time"},
        }])

    def test_property_and_schema_customizations_survive(self):
        custom = {"x-speakeasy-name-override": "Original"}
        self.assertEqual(overlay.build_actions(spec(**{
            "dto.Customer": custom,
            "ErrorResponse": {"properties": {"error": {}, "detail": {}}},
        })), [])

    def test_jsonpath_and_yaml_quoting(self):
        name = "client's \"value\""
        self.assertEqual(json.loads(overlay.quote(name)), [name])
        text = overlay.render_overlay(overlay.build_actions(spec(**{"dto." + name: {}})))
        self.assertIn("client''s", text)

    def test_invalid_spec_cannot_overwrite_overlay(self):
        with self.assertRaises(ValueError):
            overlay.build_actions({})
        self.assertIn("actions: []", overlay.render_overlay([]))

    def test_check_mode_never_rewrites(self):
        with TemporaryDirectory() as directory:
            target = Path(directory) / "overlay.yaml"
            source = Path(directory) / "spec.json"
            source.write_text(json.dumps(spec(**{"errors.ErrorCode": {}})))
            target.write_text("old")
            with patch.object(overlay, "SPEC_PATH", source), patch.object(overlay, "OVERLAY_PATH", target):
                with patch("sys.argv", ["script", "--check"]):
                    with self.assertRaises(SystemExit):
                        overlay.main()
                    self.assertEqual(target.read_text(), "old")
                    overlay.write_overlay(overlay.build_actions(json.loads(source.read_text())))
                    overlay.main()
