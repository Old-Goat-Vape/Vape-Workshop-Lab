"""Explicit bottle capacities and nicotine specifications for purchasing."""

from decimal import Decimal
import re

from scrapers.blck_variant_normalize import parse_carrier, parse_nicotine_strength_mg_ml


def bottle_key(capacity) -> str:
    return f"bottle:{Decimal(str(capacity)).normalize():f}"


def nicotine_key(kind, carrier, strength) -> str:
    if kind not in {"freebase", "salt"} or carrier not in {"PG", "VG"} or not strength:
        return ""
    return f"nicotine:{kind}:{carrier}:{Decimal(str(strength)).normalize():f}"


def bottle_identity(*texts) -> str:
    product = " ".join(str(text or "") for text in texts)
    if not re.search(r"\bbottles?\b", product, re.I):
        return ""
    sizes = {Decimal(size) for size in re.findall(r"\b(\d+(?:\.\d+)?)\s*ml\b", product, re.I)}
    return bottle_key(sizes.pop()) if len(sizes) == 1 else ""


def packaging_count(*texts) -> int | None:
    """Return the advertised count, or one for a listing sold individually."""
    label = " ".join(str(text or "") for text in texts)
    count = re.search(r"\b(?:pack of\s+(\d+)|(\d+)\s*(?:-\s*)?(?:packs?|pcs|pieces|bottles))\b", label, re.I)
    if count:
        return int(next(group for group in count.groups() if group)) or None
    if re.search(r"\b(?:pack|case|box|bundle|sets?)\b", label, re.I):
        return None
    return 1


def description_role(description, unit, channel) -> str:
    if unit == "each":
        return bottle_identity(description)
    if re.search(r"\b(?:salt\s+nic|nicotine\s+salts?|salt\s+nicotine)\b", description, re.I):
        kind = "salt"
    elif re.search(r"\bfree\s*base\b", description, re.I):
        kind = "freebase"
    else:
        return ""
    strength = parse_nicotine_strength_mg_ml(description)
    if not strength and channel in {"BLCK B2B", "BLCK B2C"}:
        match = re.search(r"/\s*(\d+(?:\.\d+)?)\s*mg\s*$", description, re.I)
        if match:
            strength = Decimal(match[1])
    return nicotine_key(kind, parse_carrier(description), strength)


def role_label(role: str) -> str:
    if role.startswith("bottle:"):
        return f"{role.split(':')[1]} ml bottle"
    if role.startswith("nicotine:"):
        _, kind, carrier, strength = role.split(":")
        return f"{kind.title()} nicotine · {strength} mg/ml · {carrier}"
    return f"{role.upper()} base"
