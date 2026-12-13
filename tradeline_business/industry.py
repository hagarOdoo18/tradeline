from functools import lru_cache
import re
import unicodedata


def normalize(value):
    value = unicodedata.normalize("NFKD", value.casefold())
    return " ".join(re.findall(r"\w+", "".join(
        ch for ch in value if not unicodedata.combining(ch) and ch != "ـ"
    )))


RULES = {
    "Manufacturing": "manufacturing|factories|مصانع|للصناعة",
    "Retail": "supermarket|hypermarket|supermarkets|سوبر ماركت",
    "Energy": "petroleum|oil and gas|للبترول",
    "Media": "advertising|media production|للدعاية والاعلان",
    "Legal services": "law firm|lawyers|للمحاماة",
    "Healthcare": "hospital|pharma|pharmaceuticals|clinic|medical|healthcare|مستشفى|مستشفي|للادوية|الطبية",
    "Education": "education|school|schools|university|academy|مدرسة|مدارس|جامعة|اكاديمية",
    "Construction": "construction|contracting|contractors|للمقاولات|المقاولات",
    "Real estate": "real estate|properties|للتطوير العقاري|للاستثمار العقاري",
    "Financial services": "bank|banking|insurance|بنك|للتامين",
    "Technology": "software|technologies|telecom|للبرمجيات|للاتصالات",
    "Hospitality": "hotel|hotels|resorts|فندق|للفنادق",
    "Food & beverage": "foods|beverages|restaurants|مطاعم|للصناعات الغذائية",
    "Logistics": "logistics|shipping|للشحن|للنقل",
}
LEGAL = "sae|limited|group|holding|llc|l l c|s a e|ltd|inc|company|corporation|شركة|شركه|مؤسسة|مؤسسه"


@lru_cache(maxsize=64)
def tokens(terms):
    return tuple(f' {normalize(term)} ' for term in terms.split('|'))


ALIASES = {
    "Financial services": {"banking", "finance", "insurance", "banks"},
    "Technology": {"it", "information technology", "computer software", "telecommunications"},
    "Healthcare": {"health care", "pharmaceutical", "hospital and health care"},
    "Education": {"higher education", "education management"},
    "Construction": {"contracting", "civil engineering"},
}


TERMS = {term.strip(): sector for sector, words in RULES.items() for term in tokens(words)}
KEYWORDS = re.compile(r"(?<!\w)(?:" + "|".join(map(re.escape, TERMS)) + r")(?!\w)")


def classify(name, company, saved, archive_name=""):
    names = list(dict.fromkeys(filter(None, (name, archive_name))))
    texts = [f" {normalize(n)} " for n in names]
    hints = {}
    for text in texts:
        for match in KEYWORDS.finditer(text):
            word = match.group()
            hints.setdefault(TERMS[word], word)
    legal = next((term.strip() for term in tokens(LEGAL) if any(term in text for text in texts)), "")
    if not (company or saved or legal or hints):
        return None
    suggestion = next(iter(hints)) if len(hints) == 1 else ""
    status = "Odoo" if saved else ("Suggested" if suggestion else "Unknown")
    if len(hints) > 1:
        status = "Ambiguous"
    elif saved and suggestion and normalize(saved) not in (
        ALIASES.get(suggestion, set()) | {normalize(suggestion)}
    ):
        status = "Check industry"
    return dict(industry=saved or suggestion or "Unclassified", saved=saved or "",
                hints=", ".join(hints), evidence=", ".join(filter(None, [*hints.values(), legal])),
                status=status, candidate=not company,
                review=not company or status != "Odoo")
