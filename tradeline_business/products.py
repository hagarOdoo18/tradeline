import re
from functools import lru_cache

ACCESSORY = re.compile(
    r"\b(?:cases?|covers?|chargers?|cables?|adapters?|protector\w*|screen|"
    r"accessor\w*|insurance|warranty|care|applecare|service|repair|battery|"
    r"keyboard|mouse|sleeve|bag|strap|band|glass|stand|hub|dock|pencil|"
    r"trade[ -]?in|discount|fee|magsafe|for|airtag|replacement|spare parts?)\b"
    r"|جراب|شاحن|حماية|كابل", re.I)
DEVICES = {
    "iPhone": r"\biphone(?=\d|\b)|ايفون|آيفون",
    "Mac": r"\b(?:macbook|imac|mac mini|mac pro|mac studio|mac)\b",
    "iPad": r"\bipad(?=\d|\b)|ايباد",
    "Watch": r"\b(?:apple watch|watch series|watch ultra)\b",
    "AirPods": r"\bairpods?\b",
}
PATTERNS = {key: re.compile(value, re.I) for key, value in DEVICES.items()}


@lru_cache(maxsize=16384)
def family_for(name, family, category):
    for text, source in [(family, "Family"), (category, "Category"), (name, "Product name")]:
        if ACCESSORY.search(text):
            return "Accessories / services", source
    matches = {}
    for text, source in [(family, "Family"), (category, "Category"), (name, "Product name")]:
        hits = [key for key, pattern in PATTERNS.items() if pattern.search(text)]
        for hit in hits:
            matches.setdefault(hit, source)
    if len(matches) > 1:
        return "Unresolved", "Conflicting device matches"
    if matches:
        return next(iter(matches.items()))
    return family or "Unresolved", "Family" if family else "No device match"


# Generic device labels can appear instead of Apple's family name in migrated data.
DEVICE_LABEL = re.compile(
    r"\b(?:devices?|laptops?|notebooks?|desktops?|tablets?|smartphones?|mobile phones?|"
    r"smart ?watches?|apple tv|vision pro|homepod|macbook\w*|iphone\w*|ipad\w*)\b|"
    r"موبايل|تابلت|لابتوب|لاب توب|ماك بوك", re.I)


def requires_abm(bucket, basis, name, family, category):
    if bucket == "Accessories / services":
        return False
    return (bucket in DEVICES or basis == "Conflicting device matches"
            or any(DEVICE_LABEL.search(text) for text in (name, family, category)))
