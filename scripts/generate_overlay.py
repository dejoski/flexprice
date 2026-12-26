#!/usr/bin/env python3
"""
generate_overlay.py — Generates .speakeasy/overlays/flexprice-sdk.yaml

Reads docs/swagger/swagger-3-0.json and produces a Speakeasy overlay that:
  - Keeps SDK names stable when a response and its model coexist
  - Strips dto. and errors. prefixes only when the target name is free
  - Names the error property detail when present and unambiguous
  - Annotates unformatted timestamp strings, including nested items

Run with --check to validate the committed overlay without writing it.
Clean schema names are retained by default. Use --rename-entities to opt in
to the original generator's shorter entity response names for a new SDK.
"""

import argparse
import json
import re
import sys
from pathlib import Path
from tempfile import NamedTemporaryFile

SPEC_PATH = Path("docs/swagger/swagger-3-0.json")
OVERLAY_PATH = Path(".speakeasy/overlays/flexprice-sdk.yaml")

# Top-level entity response types — strip Response suffix for cleaner SDK names
ENTITY_RENAMES = {
    "dto.CustomerResponse":     "Customer",
    "dto.SubscriptionResponse": "Subscription",
    "dto.InvoiceResponse":      "Invoice",
    "dto.PlanResponse":         "Plan",
    "dto.PriceResponse":        "Price",
    "dto.AddonResponse":        "Addon",
    "dto.WalletResponse":       "Wallet",
    "dto.PaymentResponse":      "Payment",
    "dto.CouponResponse":       "Coupon",
    "dto.FeatureResponse":      "Feature",
}

# Timestamp-like field name patterns — any string field matching these gets format: date-time
# Note: do not use _period — e.g. billing_period is an enum (MONTHLY), not a timestamp.
TIMESTAMP_PATTERNS = re.compile(
    r"(_at|_date|_start|_end|_time|_anchor|expires_at|expiry|"
    r"due_date|close_time|archived_at|applied_at|executed_at|failed_at|"
    r"finalized_at|completed_at|last_used_at|balance_updated_at|_due_lte)$"
)


def quote(s: str) -> str:
    """Wrap a schema name in double-quoted JSONPath bracket notation (RFC 9535)."""
    return f"[{json.dumps(s)}]"


def build_actions(spec: dict, *, rename_entities: bool = False) -> list:
    actions = []
    schemas = spec.get("components", {}).get("schemas")
    if not isinstance(schemas, dict) or not schemas:
        raise ValueError("Missing or empty OpenAPI components.schemas")
    override_key = "x-speakeasy-name-override"
    reserved = set(schemas)
    reserved.update(schema[override_key] for schema in schemas.values()
                    if isinstance(schema, dict) and isinstance(schema.get(override_key), str))

    # Mixed specs can contain both dto.CustomerResponse and Customer.
    # Never assign a second SDK name already owned by a different schema.
    for name in sorted(schemas):
        schema = schemas[name]
        if not isinstance(schema, dict):
            continue
        existing = schema.get(override_key)
        if name.startswith(("dto.", "errors.")):
            clean = name.split(".", 1)[1]
        elif rename_entities and "dto." + name in ENTITY_RENAMES:
            clean = name
        else:
            continue
        candidate = ENTITY_RENAMES.get("dto." + clean, clean) if rename_entities else clean
        if candidate in reserved and candidate != existing:
            candidate = clean
        if existing and existing != candidate:
            continue
        if candidate and candidate != name and (candidate not in reserved or candidate == existing):
            actions.append({
                "target": f"$.components.schemas{quote(name)}",
                "update": {override_key: candidate},
            })
            reserved.add(candidate)

    for error_name in ("errors.ErrorResponse", "ErrorResponse"):
        schema = schemas.get(error_name)
        if not isinstance(schema, dict):
            continue
        props = schema.get("properties")
        if not isinstance(props, dict) or "detail" in props:
            continue
        error = props.get("error")
        if isinstance(error, dict) and override_key not in error:
            actions.append({
                "target": f"$.components.schemas{quote(error_name)}.properties{quote('error')}",
                "update": {override_key: "detail"},
            })

    # ── 4. Patch timestamp fields with format: date-time ────────────────────
    def _get_properties(schema: dict) -> list[tuple[str, dict, str]]:
        """List (prop_name, prop_schema, path_suffix) for each property location.

        path_suffix is the JSONPath fragment after the schema object up to its
        ``properties`` map, e.g. ``.properties`` or ``.allOf[0].properties``, so the
        overlay target is ``...schemas["Name"]{path_suffix}["propName"]``.
        """
        out: list[tuple[str, dict, str]] = []

        def walk(node: dict, path_prefix: str) -> None:
            props = node.get("properties")
            if isinstance(props, dict):
                suffix = f"{path_prefix}.properties" if path_prefix else ".properties"
                for prop_name, prop in props.items():
                    if isinstance(prop, dict):
                        out.append((prop_name, prop, suffix))
                        walk(prop, suffix + quote(prop_name))
            for child_name in ("items", "additionalProperties"):
                child_schema = node.get(child_name)
                if isinstance(child_schema, dict):
                    walk(child_schema, f"{path_prefix}.{child_name}")
            for combiner in ("allOf", "anyOf", "oneOf"):
                subs = node.get(combiner)
                if not isinstance(subs, list):
                    continue
                for i, sub in enumerate(subs):
                    if isinstance(sub, dict):
                        child = (
                            f"{path_prefix}.{combiner}[{i}]"
                            if path_prefix
                            else f".{combiner}[{i}]"
                        )
                        walk(sub, child)

        if isinstance(schema, dict):
            walk(schema, "")
        return out

    for schema_name, schema in schemas.items():
        for prop_name, prop, path_suffix in _get_properties(schema):
            if (
                prop.get("type") == "string"
                and not any(k in prop for k in ("format", "enum", "const", "$ref", "pattern"))
                and TIMESTAMP_PATTERNS.search(prop_name)
            ):
                actions.append({
                    "target": (
                        f"$.components.schemas{quote(schema_name)}"
                        f"{path_suffix}{quote(prop_name)}"
                    ),
                    "update": {"format": "date-time"},
                })

    return sorted(actions, key=lambda a: a["target"])


def render_overlay(actions: list) -> str:
    # Write as YAML manually to avoid requiring PyYAML and to control formatting
    lines = [
        "overlay: 1.0.0",
        "info:",
        "  title: Flexprice SDK and MCP customizations",
        "  version: 2.1.1",
        "actions:" if actions else "actions: []",
    ]
    for action in actions:
        target = action["target"].replace("'", "''")
        update = action["update"]
        lines.append(f"  - target: '{target}'")
        lines.append("    update:")
        for k, v in update.items():
            lines.append(f"      {k}: {json.dumps(v)}")
    return "\n".join(lines) + "\n"


def write_overlay(actions: list) -> None:
    text = render_overlay(actions)
    OVERLAY_PATH.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", newline="\n", delete=False,
                                dir=OVERLAY_PATH.parent) as stream:
            temporary = Path(stream.name)
            stream.write(text)
        temporary.replace(OVERLAY_PATH)
    finally:
        if temporary:
            temporary.unlink(missing_ok=True)


def main() -> None:
    if not SPEC_PATH.exists():
        print(f"ERROR: {SPEC_PATH} not found. Run from repo root.", file=sys.stderr)
        sys.exit(1)

    spec = json.loads(SPEC_PATH.read_text(encoding="utf-8"))
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--rename-entities", action="store_true")
    args = parser.parse_args()
    actions = build_actions(spec, rename_entities=args.rename_entities)
    if args.check:
        if not OVERLAY_PATH.is_file() or OVERLAY_PATH.read_text(encoding="utf-8") != render_overlay(actions):
            sys.exit("SDK overlay is stale. Run python scripts/generate_overlay.py")
        return
    write_overlay(actions)

    print(f"Written {len(actions)} overlay actions to {OVERLAY_PATH}")

    # Print a summary breakdown
    name_overrides = sum(1 for a in actions if "x-speakeasy-name-override" in a["update"])
    ts_patches = sum(1 for a in actions if a["update"].get("format") == "date-time")
    print(f"  Name overrides:   {name_overrides}")
    print(f"  Timestamp patches: {ts_patches}")


if __name__ == "__main__":
    main()
