from functools import lru_cache
import re
from hashlib import sha256
import unicodedata

if __package__:
    from .account_research import ACCOUNT_RESEARCH, IDENTITY_NEEDED, REVIEW_NOTES
    from .research import MANUAL_ONLY, PUBLIC_NAMES
else:  # Standalone classifier checks
    from account_research import ACCOUNT_RESEARCH, IDENTITY_NEEDED, REVIEW_NOTES
    from research import MANUAL_ONLY, PUBLIC_NAMES


def normalize(value):
    value = unicodedata.normalize("NFKD", value.casefold().replace("ة", "ه"))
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
# Specific activity terms outrank generic business descriptors.
RULES.update({
    "Agriculture": "agriculture|agricultural|agro|الزراعية|للتنمية الزراعية|للزراعة|للاستصلاح الزراعي|الدواجن|للاستزراع",
    "Automotive": "automotive|motors|automobiles|السيارات|للسيارات|سيارات|للاطارات",
    "Travel & tourism": "travel|tours|tourism|airlines|للسياحة|السياحية|السياحي|للطيران|للسفر|للسياحه والسفر",
    "Engineering": "engineering|للهندسة|الهندسية|المهندسون|للاستشارات الهندسية|الكهروميكانيكية",
    "Entertainment & sports": "entertainment|gaming|football|للانشطة الرياضية|الرياضية|الترفيهية|للترفيه|لكرة القدم|نادي رياضي",
    "Public sector": "ministry of|embassy|سفارة|وزارة|الهيئة العامة|القنصلية|رئاسة مجلس",
    "Nonprofit": "charity|unicef|unhcr|red crescent|nonprofit|الخيرية|للاعمال الخيرية|جمعية|للتنمية المجتمعية",
    "Security": "guarding|security services|للحراسة|للحراسات|للخدمات الامنية|للامن والحراسة",
    "Professional services": "translation|translators|accountants|auditing|recruitment|outsourcing|human resources|للمحاسبة|للمراجعة|للترجمة|للتوظيف|الموارد البشرية|للموارد البشرية|للحلول الادارية|الادارية",
    "Facilities management": "facilities management|facility management|لادارة المنشات|لادارة المرافق|للنظافة|لخدمات النظافة|للصيانة والنظافة",
    "Fashion & textiles": "garments|textiles|fashion|للملابس|الملابس|للمنسوجات|للغزل|والنسيج|للازياء|للاقمشة",
    "Consumer goods": "cosmetics|furniture|التجميل|للاثاث|والاثاث|للمفروشات|المنزلية|للعطور|للمستحضرات|للاجهزة المنزلية",
    "Printing & packaging": "packaging|printing|للطباعة|والتغليف|للتعبئة|للنشر|دار نشر|مطابع",
    "Chemicals": "chemicals|paints|للدهانات|للكيماويات|الكيماوية|للبلاستيك|للاسمدة",
})
EXTRA = {
    "Manufacturing": "factory|للتصنيع|لتصنيع|مصنع|المعدنية|للصناعه|للكابلات|للاجهزة الكهربائية|الكهربائية|الكهرابائيه|للاسمنت|للحديد|للصلب|اليكتريك",
    "Retail": "retail|e commerce|للتجارة الالكترونية|هايبر ماركت|للتجزئة|ماركت",
    "Energy": "solar|energy|gas and oil|الطاقة|للطاقة|للبترول|لخدمات البترول|البترولية|للكهرباء|للبترول والغاز|للغاز",
    "Media": "marketing|broadcast|media|advertising agency|public relations|digital marketing|للدعاية|الاعلان|للاعلان|الاعلانية|الاعلامية|للاعلام|للانتاج الفني|السينمائي|الاعلامي|الفني|التسويقية|للعلاقات العامة|لتنظيم المعارض|للمعارض|للمؤتمرات|للتصوير|للدعايا|القنوات الفضائية",
    "Legal services": "legal services|law office|المحاماة|القانونية|محامون",
    "Healthcare": "pharmaceutical|biopharmaceuticals|hospital group|health|pharmacy|pharmacies|hospitals|dental|diagnostics|labs medical|pharmaceutical industries|صيدليات|صيدلية|مستشفيات|للخدمات الطبية|للادويه|العلاجية|للمستلزمات الطبية|للصناعات الدوائية|للرعاية الصحية|للمستحضرات الطبية|للتجهيزات الطبية|الصحية|الدوائية|للطب|الطبي|للاجهزة الطبية",
    "Education": "training|college|learning|educational|institutes|للتعليم|تعليم|التعليمية|للتدريب|للتدريب والاستشارات|التعليم|معهد|الجامعة|المدرسة|المدارس|للتعليم والتدريب",
    "Construction": "builders|للانشاءات|الانشاءات|للبناء|البناء|للتشييد|للتشطيبات|للمقاولات العامة|مقاولات|للمقاولات والتوريدات|للانشاء والتعمير|للتعمير|الخرسانة",
    "Real estate": "realty|realestate|property development|العقاري|العقارية|للعقارات|العقارات|العمرانية|العمراني|السادس من اكتوبر للتنمية و الاستثمار|للتسويق العقاري|للتنمية العمرانية|للاستثمار العقارى|للتطوير العقارى",
    "Financial services": "financial|finance|capital markets|leasing|microfinance|payments|securities|البنك|للبنوك|للتمويل|التمويل|المالية|المالي|للتامينات|التمويلي|للاوراق المالية|للمدفوعات|للدفع الالكتروني|للتمويل العقاري|لتداول الاوراق المالية|المصرفية|للتأجير التمويلي",
    "Technology": "technology|telecommunications|computer|computers|it services|it company|cloud computing|internet services|data services|information management|tech solutions|لتكنولوجيا|للتكنولوجيا|المعلومات|معلومات|بيج داتا|للبرمجيات|برمجيات|البرمجيات|لبرمجيات|التكنولوجية|للانترنت|للحاسبات|الحاسبات|للكمبيوتر|كمبيوتر|للنظم|للاتصال|الاتصالات|للشبكات|لنظم المعلومات|تكنولوجيا|تكنولوجي|للذكاء الاصطناعي|للحلول الرقمية|للخدمات الرقمية|تقنية المعلومات|لتقنية المعلومات|الالكترونيات|للالكترونيات",
    "Hospitality": "resort|hospitality|للفندقة|الفندقية|الفنادق|للمنتجعات|المنتجعات",
    "Food & beverage": "food|beverage|restaurant|coffee|dairy|catering|للمطاعم|للاغذية|للمشروبات|الغذائية|غذائية|للمواد الغذائية|للصناعات الغذائيه|مطعم|للبن|للالبان|للحلويات|للمخبوزات|المطاعم|لادارة المطاعم|كافيه",
    "Logistics": "freight|courier|transport|delivery|لوجستيات|اللوجستية|اللوجيستية|النقل|لنقل|الشحن|للتخليص الجمركي|للتوصيل|للخدمات اللوجستية|البحري",
}
for sector, words in EXTRA.items():
    RULES[sector] += "|" + words

BROAD = {
    "Trade & distribution": "trading|trade|distribution|للتجارة|للتوريدات|تجارة|التجارة|التجارية|للاستيراد|للتوزيع|لتجارة|التوزيع|والتوزيع|توريدات|التوريدات|للتصدير|للتوكيلات|والتوكيلات|للتسويق والتوزيع",
    "Manufacturing": "industry|industries|للصناعات|الصناعات|الصناعية",
    "Professional services": "consulting|consultants|للاستشارات|للاستشارات والخدمات|استشارات|الاستشارية|الاستشارات",
    "Media": "للتسويق|التسويق",
    "Holdings & investment": "holding|holdings|investments|القابضة|للاستثمار|للاستثمارات|للاستثمار والتنمية|لادارة الاستثمارات",
}

LEGAL = "الشركة|مجموعة|ش م م|ذ م م|sae|limited|group|holding|llc|l l c|s a e|ltd|inc|company|corporation|شركة|شركه|مؤسسة|مؤسسه"


@lru_cache(maxsize=64)
def tokens(terms):
    return tuple(f' {normalize(term)} ' for term in terms.split('|'))


ALIASES = {
    "Financial services": {"banking", "finance", "insurance", "finance insurance", "banks", "bank", "financial services banking", "بنوك", "البنوك", "خدمات مالية"},
    "Technology": {"it", "information technology", "computer software", "telecommunications", "information technology and services", "it services", "تكنولوجيا المعلومات"},
    "Healthcare": {"health care", "pharmaceutical", "hospital and health care", "pharmaceuticals", "medical", "الرعاية الصحية"},
    "Education": {"higher education", "education management", "التعليم"},
    "Construction": {"contracting", "civil engineering", "المقاولات"},
    "Real estate": {"realestate", "العقارات", "real estate development"},
    "Logistics": {"logistics and supply chain", "transport and logistics"},
    "Food & beverage": {"food and beverages", "food and beverage", "food beverages"},
    "Media": {"marketing and advertising", "media production"},
}


# Alternate spellings, common transliterations and public brand indicators.
# These are estimates, never verified customer identities.
BRANDS = {
    "Technology": "microsoft|google cloud|amazon data services|ibm|sap egypt|oracle|cisco|vodafone|orange egypt|etisalat|telecom egypt|foodics|barq systems|contentsquare|bizimply|ejada systems|it worx|itworx|accenture|اكسنشر|جيزه للانظمه|فودافون|اورانج مصر|مايكروسوفت|rsa security|tiktok",
    "Financial services": "visa egypt|emirates nbd|mastercard|hsbc|qnb|cib egypt|fawry|فوري للدفع|الاهلي ممكن|سي اي كابيتال|تكافل مصر",
    "Healthcare": "amgen|astrazeneca|haleon|pfizer|roche egypt|sandoz|servier|msd egypt|novartis|نوفارتس|معامل مبره العصافره",
    "Professional services": "pwc|pricewaterhouse coopers|deloitte|kpmg|ورك موشن",
    "Legal services": "وايت اند كيس|ادسيرو",
    "Logistics": "dhl|fedex|aramex|ارامكس|maersk|delivery hero|كونا ناجل",
    "Automotive": "غبور مصر|toyota|mercedes benz|bmw egypt|ناسيتا",
    "Consumer goods": "nivea|unilever|procter and gamble|تاكي فايتا",
    "Retail": "carrefour|بريد فاست|بيم ستورز|يونيتد جروسرز",
    "Construction": "حسن علام للانشاءات|اوراسكوم للانشاءات",
    "Real estate": "اعمار مصر|اوراسكوم للتنميه|السادس من اكتوبر للتنميه والاستثمار|sodic|palm hills|طلعت مصطفي",
    "Energy": "exxonmobil|total energies|شيفرون|ماستر جاس|سيمنس جاميسا|شل مصر",
    "Food & beverage": "nestle|pepsico|coca cola|كوكاكولا|بيبسيكو|نستله|سموكري",
    "Manufacturing": "حديد عز|اميرسون ايجيبت|emerson egypt|اطلس كبكو|سيراميكا كليوباترا",
    "Engineering": "siemens mobility",
    "Facilities management": "apleona",
    "Media": "informa egypt|روتانا استوديوز",
    "Chemicals": "جيوفدان|نالكو مصر",
    "Nonprofit": "الهيئه القبطيه الانجيليه",
    "Printing & packaging": "combibloc",
}
MORE = {
    "Technology": "systems integration|communication company|الالكترونية|والتكنولوجيا|الكمبيوتر|للتحول الرقمي|البرمجية|الذكاء الاصطناعي|تكنولوجيز|للتكنولوجيه|تكنولوجيا المعلومات|لتكنولوجيات المعلومات|لحلول البرمجيات|لتقنيه|للتقنية",
    "Automotive": "لتصنيع وسائل النقل|auto group|اوتو|نيوموتورز|لتصنيع وتجميع السيارات|الهندسية للسيارات",
    "Manufacturing": "لصناعه المعادن|اسمنت|الحديد|المعادن|درفله|لدرفله|لتشكيل المعادن|الزنك|للزنك|للمواسير|تصنيع|كابلات|المواسير|للفيبر جلاس|بورسيلين|زجاج|سيراميك",
    "Healthcare": "فارما|هيلث كير|للصحه الحيوانيه|دواييه|مستلزمات طبية|للتوريدات الطبية|pharmaceuticals",
    "Hospitality": "للفنادق والمنتجعات السياحية|للفنادق و المنتجعات السياحيه|للفنادق و المنشات السياحية",
    "Food & beverage": "فودز|الاغذية|اغذية|للتغذية|الالبان|سناكس|للمطاعم السياحية",
    "Energy": "النفط|بتروليوم|بيتروليوم|البترول|انرجي|انيرجي|غاز|بترول",
    "Agriculture": "للتفريخ|لتغذية الحيوان|الزراعي|الريف المصري",
    "Engineering": "للعماره|للديكور|والديكور|التكييف|لانظمة التحكم|اوتوميشن",
    "Media": "ميديا|فيلم|فيلمز|للحفلات|استوديوز|لتنظيم المؤتمرات|وتنظيم المعارض",
    "Financial services": "الاكتتاب|التحصيل الالكتروني|التمويلية",
    "Construction": "للانشاءت|للخرسانة|للمقاولات الكهروميكانيكيه",
    "Real estate": "للاسكان|والتعمير|العقاريون|للتطوير العقاري|للاسكان والتعمير",
    "Travel & tourism": "للسياحية|الطيران|مطار|السياحه",
    "Logistics": "للملاحة|الملاحية|للمواني|لوجستكس|للخدمات اللوجيستية",
    "Printing & packaging": "للعبوات|الكرتون",
    "Security": "لامن والحراسة|للامن",
    "Legal services": "القانوني|الملكية الفكرية",
    "Fashion & textiles": "للنسيج|للصباغة|تكستايل|والصباغه",
    "Professional services": "كونسلت|كونسلتينج|لدراسات الجدوي|لادارة المشروعات|وادارة المشروعات|ولادارة المشروعات",
    "Retail": "للاسواق الحرة|محلات|بالتجزئة",
    "Entertainment & sports": "كازينوز",
    "Chemicals": "الكيماويات|والبلاستيك|والكيماويات",
    "Mining": "للتعدين|mining",
    "Utilities & environment": "مياه الشرب|البيئة|البيئية|للمياه|لمعالجة المياه",
}
for sector, words in MORE.items():
    RULES[sector] = "|".join(filter(None, [RULES.get(sector), words]))
BROAD["Trade & distribution"] += "|لتوزيع|تريدنج|تريد|والتجارة|والتجاره|والتوريدات|للتجاره و التوزيع و التسويق"
BROAD["Holdings & investment"] += "|الاستثماريه|انفيستمنت"
BROAD["Business services"] = "business services|للخدمات|للخدمات المتكاملة|خدمات الاعمال|للخدمات العامه"


def pattern(rules):
    terms = {term.strip(): sector for sector, words in rules.items() for term in tokens(words)}
    return terms, re.compile(r"(?<!\w)(?:" + "|".join(map(re.escape, sorted(terms, key=len, reverse=True))) + r")(?!\w)")


REFERENCES = {
    "bmb solutions": ("Technology", "https://bmbgroup.com/about-us/"),
    "amico of egypt": ("Healthcare", "https://www.amicogroup.com/getintouch/"),
    "hvd egypt": ("Healthcare", "https://hvdlifesciences.com/contact"),
    "gure truck": ("Logistics", "https://guretruck.com/"),
    "dyninno egypt": ("Travel & tourism", "https://dyninno.com/en/offices/egypt/"),
    "الشبه المصريه": ("Chemicals", "https://www.eos.org.eg/ar/product/91?mark_type=1"),
    "بريد فاست": ("Retail", "https://breadfast.com/"),
    "اداره القري الذكيه": ("Real estate", "https://www.smart-villages.com/about-smart-village/"),
    "انفستيا": ("Financial services", "https://fra.gov.eg/en/company_records/company-record-284n-3/"),
    "الرباعيه فورتكس": ("Fashion & textiles", "https://www.expoegypt.gov.eg/co/الشركة-الرباعية-للنسجيات"),
    "حسن علام": ("Construction", "https://itda.gov.eg/CRM/882/CRA28.pdf#page=19"),
    "rayda inc": ("Technology", "https://rayda.co/terms-and-condition"),
    "ibs international business systems": ("Technology", "https://www.ibs.com.eg/about-ibs/"),
    "ترين ايجيبت": ("Engineering", "https://trane-eg.com/"),
    "aquacap": ("Printing & packaging", "https://aquacapegypt.com/about-us/"),
    "all for one egypt": ("Technology", "https://careers.all-for-one.com/en/locations/egypt/"),
    "bupa egypt": ("Financial services", "https://www.bupaglobal.com/en/egypt"),
    "treyd services": ("Financial services", "https://www.treyd.se/en/about"),
    "egast": ("Agriculture", "https://www.egast-eg.com/about.html"),
    "yardex": ("Manufacturing", "https://yardex.com/contacts/"),
    "kemisan": ("Engineering", "https://kemisan.com/en/about"),
    "flat6labs": ("Holdings & investment", "https://flat6labs.com/funds-type/pre-series-a/"),
    "دي سكويرز": ("Technology", "https://dsquares.com/about-us/"),
    "dsquares": ("Technology", "https://dsquares.com/about-us/"),
}
for brand, (category, url) in REFERENCES.items():
    BRANDS[category] = "|".join(filter(None, [BRANDS.get(category), brand]))
BRAND = pattern(BRANDS)
SPECIFIC = pattern(RULES)
GENERAL = pattern(BROAD)
LEGAL_TERMS, LEGAL_RE = pattern({"company": LEGAL})
# Most retail names have no possible starting word. Skip the large regexes for them.
STARTS = frozenset(term.split()[0] for words in (LEGAL_TERMS, BRAND[0], SPECIFIC[0], GENERAL[0])
                   for term in words)


def has_signal(name, alias):
    for raw in (name, alias):
        if raw:
            text = normalize(raw)
            if STARTS.isdisjoint(text.split()):
                continue
            if LEGAL_RE.search(text) or BRAND[1].search(text) or SPECIFIC[1].search(text) or GENERAL[1].search(text):
                return True
    return False


SECTORS = sorted(set(RULES) | set(BROAD) | set(BRANDS) | {entry[0] for entry in ACCOUNT_RESEARCH.values()})
CANONICAL = {normalize(name): sector for sector in SECTORS
             for name in ALIASES.get(sector, set()) | {normalize(sector)}}


def canonical(name):
    return CANONICAL.get(normalize(name), name)


def compare(industry, saved):
    if not saved:
        return "Missing in Odoo"
    if industry == "Unclassified":
        return "Needs research"
    if normalize(canonical(saved)) == normalize(canonical(industry)):
        return "Match"
    return "Different"


# Approval is specific to the full reviewed name, including legal suffixes.
SOURCES = {normalize(key): value for key, value in PUBLIC_NAMES.items()}


def classify(name, company, saved, archive_name="", *, account_key=None):
    aliases = [archive_name] if isinstance(archive_name, str) else archive_name
    texts = list(dict.fromkeys(normalize(n) for n in [name, *(aliases or [])] if n))
    legal = next((m.group() for text in texts if (m := LEGAL_RE.search(text))), "")
    hints = {}
    sources = {}
    held = any(sha256(text.encode()).hexdigest() in MANUAL_ONLY for text in texts)
    for text in texts:
        match = SOURCES.get(text)
        if match:
            sector, url = match
            hints.setdefault(sector, text)
            sources.setdefault(sector, url)
    origin = "Approved source"
    if not hints:
        for origin, (terms, regex) in (
            ("Business activity", SPECIFIC),
            ("Brand estimate", BRAND), ("Broad activity", GENERAL),
        ):
            for text in texts:
                for match in regex.finditer(text):
                    word = match.group()
                    hints.setdefault(terms[word], word)
            if hints:
                break
    if not (company or saved or legal or hints):
        return None
    industry = next(iter(hints)) if len(hints) == 1 and not held else "Unclassified"
    # Restrict this review to the specific account and current billing name.
    # Administrator decisions are applied last by _annotate_reviews.
    identity_needed = False
    note = None
    if account_key and name and company and not (origin == "Approved source" and industry != "Unclassified"):
        digest = sha256((account_key + "\0" + normalize(name)).encode()).hexdigest()
        note = REVIEW_NOTES.get(digest)
        identity_needed = digest in IDENTITY_NEEDED
        entry = ACCOUNT_RESEARCH.get(digest)
        if entry:
            sector, decision, confidence, method, reason, url = entry
            pending = decision == "Tentative"
            comparison = compare(sector, saved)
            return dict(industry=sector, hints=sector,
                        status=decision, origin=method, confidence=confidence, evidence=reason,
                        saved=saved or "", reference=url, candidate=False,
                        comparison=comparison,
                        review=pending or comparison != "Match")
    comparison = compare(industry, saved)
    if industry == "Unclassified":
        origin = "Needs research"
        status_reason = "Identity needed" if identity_needed else "More evidence"
    status = ("Unknown" if held else "Approved" if origin == "Approved source" else
              "Ambiguous" if len(hints) > 1 else "Unknown" if not hints else
              "Check industry" if comparison == "Different" else "Suggested")
    reference = sources.get(industry) or REFERENCES.get(hints.get(industry), ("", ""))[1]
    evidence = ", ".join(filter(None, [*hints.values(), legal]))
    if note and industry == "Unclassified":
        status_reason, evidence = note
    return dict(industry=industry, research=status_reason if industry == "Unclassified" else "", reference=reference, saved=saved or "", comparison=comparison, origin=origin,
                hints=", ".join(hints), evidence=evidence,
                status=status, candidate=not company,
                review=not company or comparison != "Match" or origin in ("Broad activity", "Brand estimate"))


# Exact labels from Contacts. Relationship tags and cross-sector labels
# (e.g. Supplier (B2B), Manufacturing & Logistics) give no unique sector.
TAG_LABELS = {
    "Technology": ("Computer services", "System intergartor", "Systems integrator",
                   "Systems integration design", "Computer Equipment and Accessories",
                   "Computer programmers", "Software or hardware engineering",
                   "Technology and Software", "Telecom", "IT Management Soloutions",
                   "Information Technology Broadcasting and Telecommunications"),
    "Financial services": ("Banking, Financial services & fintech", "Banking institutions", "Accounting and finance", "Banking and investment"),
    "Media": ("Media & Marketing",),
    "Real estate": ("Real state",),
    "Energy": ("Oil & Gas", "Energy & Renewables"),
    "Healthcare": ("Pharma", "Drugs and Pharmaceutical Products", "Medical science and research"),
    "Public sector": ("Gov. sector",),
    "Education": ("Univercsity", "School"),
    "Utilities & environment": ("Water / Environmental Services",),
    "Food & beverage": ("local coffee shop",),
    "Retail": ("E-commerce",),
    "Business services": ("Management advisory services", "Management advisory service",
                          "Business and corporate management consultation services"),
    "Fashion & textiles": ("Clothing", "Fabrics and leather production"),
    "Engineering": ("Mechanical engineering", "Electrical and electronic engineering",
                    "Engineering and Research and Technology Based Services"),
    "Consumer goods": ("FMCG", "Cosmetics"),
    "Automotive": ("Motor vehicles", "Vehicle maintenance and repair services"),
    "Trade & distribution": ("Non-specialized wholesale trade.",),
    "Hospitality": ("Hotels and motels and inns",),
}
TAG_SECTORS = {**CANONICAL, **{normalize(label): sector for sector, labels in TAG_LABELS.items()
                              for label in labels}}


def tag_sector(name):
    return TAG_SECTORS.get(normalize(name))


def tag_industry(tags, resolve=tag_sector):
    return " | ".join(sorted({resolve(label) for label in tags} - {None}))


def apply_tags(c, resolve=tag_sector):
    """Compare with active contact tags only, after administrator decisions."""
    c["saved"] = sector = tag_industry(c.get("tags", []), resolve)
    if not sector:
        c["comparison"] = "Missing in Odoo"
        if c.get("partner"):
            c["review"] = True
    elif " | " in sector:
        c.update(comparison="Tag conflict", review=True)
    elif c["industry"] == "Unclassified":
        if not c.get("hints"):
            c.update(industry=sector, hints=sector, research="", status="Tagged", origin="Odoo tag",
                     confidence="Low", comparison="Tag only", review=True,
                     evidence="Industry inferred from contact tags only. Confirm the business activity.")
        else:
            c.update(comparison="Needs research", review=True)
    else:
        comparison = compare(c["industry"], sector)
        c.update(comparison=comparison, review=bool(
            comparison != "Match"
            or c["status"] == "Tentative" or c["origin"] in ("Broad activity", "Brand estimate")))


def supplier_tag(name):
    return bool(re.search(r"\b(?:suppliers?|resellers?|مورد|موردين|الموردين|الموردون)\b", normalize(name)))


def business_tag(name):
    return bool(supplier_tag(name) or re.search(r"\b(?:b2b|smb|corporate|business|enterprise)\b", normalize(name)))


def researched(key, name):
    digest = sha256((key + "\0" + normalize(name)).encode()).hexdigest()
    return digest in ACCOUNT_RESEARCH or digest in REVIEW_NOTES or digest in IDENTITY_NEEDED
