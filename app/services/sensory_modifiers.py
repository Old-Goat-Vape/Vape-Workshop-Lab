"""Independent modifier vocabulary: IDs are shared across all descriptors.
Labels describe perceived character, not verified ingredients or processing.
"""
MODIFIER_GROUPS = (
    ("Maturity", (
        ("green", "Green"),
        ("underripe", "Underripe"),
        ("ripe", "Ripe"),
        ("overripe", "Overripe"),
    )),
    ("Freshness", (
        ("fresh", "Fresh"),
        ("stale", "Stale"),
        ("aged", "Aged"),
    )),
    ("Preparation", (
        ("raw", "Raw"),
        ("cooked", "Cooked"),
        ("baked", "Baked"),
        ("boiled", "Boiled"),
        ("stewed", "Stewed"),
    )),
    ("Heat treatment", (
        ("roasted", "Roasted"),
        ("toasted", "Toasted"),
        ("caramelised", "Caramelised"),
        ("charred", "Charred"),
        ("burnt", "Burnt"),
        ("smoky", "Smoky"),
    )),
    ("Preservation", (
        ("dried", "Dried"),
        ("candied", "Candied"),
        ("jammy", "Jammy"),
        ("preserved", "Preserved"),
        ("fermented", "Fermented"),
        ("cured", "Cured"),
    )),
    ("Texture-associated character", (
        ("juicy", "Juicy"),
        ("pulpy", "Pulpy"),
        ("creamy", "Creamy"),
        ("buttery", "Buttery"),
        ("syrupy", "Syrupy"),
        ("powdery", "Powdery"),
        ("waxy", "Waxy"),
    )),
    ("Authenticity", (
        ("natural_like", "Natural-like"),
        ("artificial_like", "Artificial-like"),
    )),
    ("Aromatic character", (
        ("perfumed", "Perfumed"),
        ("pungent", "Pungent"),
        ("fragrant", "Fragrant"),
        ("muted", "Muted"),
    )),
    ("Processing character", (
        ("concentrated_like", "Concentrated-like"),
        ("diluted_like", "Diluted-like"),
        ("extract_like", "Extract-like"),
        ("processed_like", "Processed-like"),
    )),
    ("Complexity", (
        ("simple", "Simple"),
        ("complex", "Complex"),
        ("layered", "Layered"),
    )),
)
MODIFIER_LABELS = {key: label for _, items in MODIFIER_GROUPS for key, label in items}
DESCRIPTOR_INTENSITY = {
    "1": "Low", "2": "Medium", "3": "High", "4": "Very high",
    "5": "Overpowering",
}
