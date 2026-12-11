"""Document Field Extraction and Type Parsers

This module provides document-type-specific field extraction logic using regex patterns
and per-field confidence calculation.

Supports:
- Aadhaar Card (12-digit UID with Verhoeff checksum, masked UID, DOB/year, gender)
- Income Certificate (Income amount, certificate number)
- Caste Certificate (Category incl. SC/ST/OBC/VJ/NT/SBC/EWS, certificate number)
- Marksheet (Percentage/CGPA, roll/seat number)
- Bonafide Certificate (institution keywords)

Confidence model
----------------
Each parser scores the fields it needs (weighted) plus a small bonus when the
text contains keywords typical of that document. Field confidence is driven by
how strong the match is (e.g. a checksum-valid Aadhaar number) and only
moderately by raw OCR word confidence, because Tesseract's per-word confidence
on phone photos is noisy (often 60-80%) even when the digits are read correctly.

Satisfies Requirements: 17.2, 17.3, 17.4, 17.5, 17.6
"""

import re
import logging
from typing import Dict, Any, List, Optional

logger = logging.getLogger(__name__)


# Characters Tesseract commonly confuses with digits inside number groups
_DIGIT_FIXES = str.maketrans({"O": "0", "o": "0", "D": "0", "Q": "0",
                              "I": "1", "l": "1", "|": "1", "i": "1",
                              "S": "5", "s": "5", "B": "8", "Z": "2", "z": "2"})


def _has_any(text: str, keywords: List[str]) -> bool:
    low = text.lower()
    return any(k.lower() in low for k in keywords)


class DocumentParser:
    """Base document parser interface with helper methods."""

    KEYWORDS: List[str] = []

    @staticmethod
    def calculate_confidence(found: bool, pattern_strength: float = 1.0, ocr_conf: float = 0.9) -> float:
        """Calculate field-level confidence score between 0.0 and 1.0.

        OCR confidence contributes 30%; the strength of the pattern match 70%.
        """
        if not found:
            return 0.0
        ocr_conf = min(max(ocr_conf or 0.0, 0.0), 1.0)
        score = pattern_strength * (0.7 + 0.3 * ocr_conf)
        return min(max(score, 0.0), 1.0)

    @staticmethod
    def weighted(field_confidences: Dict[str, float], weights: Dict[str, float],
                 keyword_found: bool, keyword_weight: float) -> float:
        total = sum(field_confidences.get(k, 0.0) * w for k, w in weights.items())
        if keyword_found:
            total += keyword_weight
        return round(min(max(total, 0.0), 1.0), 4)

    def result(self, doc_type: str, extracted: Dict[str, Any], field_conf: Dict[str, float],
               overall: float, keyword_found: bool, missing_msg: Optional[str] = None) -> Dict[str, Any]:
        missing = [k for k, v in extracted.items() if v in (None, "")]
        return {
            'document_type': doc_type,
            'extracted_fields': extracted,
            'field_confidences': field_conf,
            'overall_confidence': overall,
            'document_type_matched': keyword_found,
            'missing_fields': missing,
            'message': missing_msg if missing else None,
        }


# --------------------------------------------------------------------------- #
# Aadhaar
# --------------------------------------------------------------------------- #
_VERHOEFF_D = [
    [0, 1, 2, 3, 4, 5, 6, 7, 8, 9], [1, 2, 3, 4, 0, 6, 7, 8, 9, 5],
    [2, 3, 4, 0, 1, 7, 8, 9, 5, 6], [3, 4, 0, 1, 2, 8, 9, 5, 6, 7],
    [4, 0, 1, 2, 3, 9, 5, 6, 7, 8], [5, 9, 8, 7, 6, 0, 4, 3, 2, 1],
    [6, 5, 9, 8, 7, 1, 0, 4, 3, 2], [7, 6, 5, 9, 8, 2, 1, 0, 4, 3],
    [8, 7, 6, 5, 9, 3, 2, 1, 0, 4], [9, 8, 7, 6, 5, 4, 3, 2, 1, 0],
]
_VERHOEFF_P = [
    [0, 1, 2, 3, 4, 5, 6, 7, 8, 9], [1, 5, 7, 6, 2, 8, 3, 0, 9, 4],
    [5, 8, 0, 3, 7, 9, 6, 1, 4, 2], [8, 9, 1, 6, 0, 4, 3, 5, 2, 7],
    [9, 4, 5, 3, 1, 2, 6, 8, 7, 0], [4, 2, 8, 6, 5, 7, 3, 9, 0, 1],
    [2, 7, 9, 3, 8, 0, 6, 4, 1, 5], [7, 0, 4, 6, 9, 1, 3, 2, 5, 8],
]


def verhoeff_valid(number: str) -> bool:
    """Aadhaar numbers carry a Verhoeff check digit."""
    if not number.isdigit():
        return False
    c = 0
    for i, ch in enumerate(reversed(number)):
        c = _VERHOEFF_D[c][_VERHOEFF_P[i % 8][int(ch)]]
    return c == 0


def mask_aadhaar(number: str) -> str:
    """UIDAI rules: only the last 4 digits may be displayed / stored."""
    return f"XXXX XXXX {number[-4:]}"


class AadhaarParser(DocumentParser):
    """Parser for Aadhaar cards (front side, e-Aadhaar letter, masked Aadhaar).

    **Validates: Requirement 17.3** - Aadhaar field extraction using 12-digit UID regex
    """

    # Kept for backward compatibility
    UID_REGEX = r'\b[2-9]{1}\d{3}\s?\d{4}\s?\d{4}\b'
    # Tolerant: digit-ish chars in 3 groups of 4, separated by spaces/hyphens/dots
    _UID_LOOSE = re.compile(r'(?<![\dA-Za-z])([2-9OoIlSBZ][\dOoIlSBZ]{3})[ \t\-.]{0,3}'
                            r'([\dOoIlSBZ]{4})[ \t\-.]{0,3}([\dOoIlSBZ]{4})(?![\dA-Za-z])')
    _UID_MASKED = re.compile(r'(?:[Xx*]{4}[\s\-]{0,3}){2}(\d{4})\b')
    _VID = re.compile(r'\bVID\b[ \t:]*\d{4}[ \t]?\d{4}[ \t]?\d{4}[ \t]?\d{4}', re.IGNORECASE)

    _DATE = r'(\d{2}[/\-.]\d{2}[/\-.]\d{4})'
    DOB_REGEX = r'\b(DOB|D\.O\.B|Date of Birth|Year of Birth|YOB)[:\s]*(\d{2}/\d{2}/\d{4}|\d{4})\b'
    _DOB_LABELLED = re.compile(
        r'(?:DOB|D0B|D\.O\.B\.?|Date\s*of\s*Birth|जन्म\s*तिथि|जन्मतिथि)\s*[:/\-]?\s*' + _DATE,
        re.IGNORECASE)
    _YOB_LABELLED = re.compile(r'(?:Year\s*of\s*Birth|YOB|जन्म\s*वर्ष)\s*[:/\-]?\s*((?:19|20)\d{2})',
                               re.IGNORECASE)
    _ANY_DATE = re.compile(r'\b' + _DATE + r'\b')
    _GENDER = re.compile(r'\b(MALE|FEMALE|TRANSGENDER)\b|(पुरुष|महिला|स्त्री)', re.IGNORECASE)

    KEYWORDS = ["aadhaar", "aadhar", "आधार", "uidai", "unique identification",
                "government of india", "भारत सरकार", "enrolment no", "मेरा आधार"]

    def _find_uid(self, text: str):
        """Return (uid, strength). Prefers checksum-valid numbers."""
        clean_text = self._VID.sub(" ", text)  # ignore the 16-digit Virtual ID
        best = None
        for m in self._UID_LOOSE.finditer(clean_text):
            raw = "".join(m.groups())
            digits = raw.translate(_DIGIT_FIXES)
            if not digits.isdigit() or digits[0] in "01":
                continue
            exact = raw.isdigit()
            if verhoeff_valid(digits):
                return digits, (1.0 if exact else 0.95)
            if best is None:
                best = (digits, 0.75 if exact else 0.65)  # 12 digits but checksum fails -> OCR slip?
        if best:
            return best
        m = self._UID_MASKED.search(text)
        if m:
            return f"XXXXXXXX{m.group(1)}", 0.85
        return None, 0.0

    def parse(self, ocr_text: str, ocr_confidence: float = 0.9) -> Dict[str, Any]:
        extracted: Dict[str, Any] = {}
        field_confidences: Dict[str, float] = {}
        text = ocr_text or ""

        # 1. UID extraction (12 digits)
        uid, strength = self._find_uid(text)
        extracted['aadhaar_number'] = uid
        field_confidences['aadhaar_number'] = self.calculate_confidence(uid is not None, strength, ocr_confidence)

        # 2. DOB / Year of birth extraction
        dob, dob_strength = None, 0.0
        m = self._DOB_LABELLED.search(text)
        if m:
            dob, dob_strength = m.group(1).replace("-", "/").replace(".", "/"), 0.95
        else:
            m = self._YOB_LABELLED.search(text)
            if m:
                dob, dob_strength = m.group(1), 0.9
            else:
                m = self._ANY_DATE.search(text)
                if m:
                    dob, dob_strength = m.group(1).replace("-", "/").replace(".", "/"), 0.75
        extracted['dob'] = dob
        field_confidences['dob'] = self.calculate_confidence(dob is not None, dob_strength, ocr_confidence)

        # 3. Gender (informational, not scored)
        g = self._GENDER.search(text)
        if g:
            val = (g.group(1) or g.group(2)).upper()
            extracted['gender'] = {"पुरुष": "MALE", "महिला": "FEMALE", "स्त्री": "FEMALE"}.get(val, val)

        keyword_found = _has_any(text, self.KEYWORDS)
        overall = self.weighted(field_confidences, {'aadhaar_number': 0.65, 'dob': 0.20},
                                keyword_found, 0.15)
        # A checksum-valid UID on its own is strong evidence of an Aadhaar card
        if uid and strength >= 0.95 and not keyword_found:
            overall = round(min(1.0, overall + 0.10), 4)

        return self.result('aadhaar', extracted, field_confidences, overall, keyword_found,
                           "Could not read the 12-digit Aadhaar number. Upload a clear, well-lit, "
                           "uncropped photo of the front side, or an unlocked PDF."
                           if not uid else None)


# --------------------------------------------------------------------------- #
# Income certificate
# --------------------------------------------------------------------------- #
class IncomeCertificateParser(DocumentParser):
    """Parser for Income Certificates.

    **Validates: Requirement 17.4** - Income certificate field extraction
    """

    INCOME_REGEX = r'\b(Annual Income|Total Income|Income)[:\s]*₹?\s*([\d,]+)\b'
    _INCOME = re.compile(
        r'(?:annual\s+income|total\s+income|family\s+income|income|उत्पन्न|आय|वार्षिक\s+आय)'
        r'[^\d₹]{0,60}?(?:₹|rs\.?|inr|रु\.?|रुपये)?\s*([\d][\d,]{2,})(?:\s*/-)?',
        re.IGNORECASE)
    _RUPEES = re.compile(r'(?:₹|rs\.?|inr|रु\.?)\s*([\d][\d,]{3,})(?:\.\d{1,2})?(?:\s*/-)?', re.IGNORECASE)
    _CERT_NO = re.compile(r'(?:certificate|cert\.?|sr\.?|serial|ref(?:erence)?)\s*(?:no|number|क्र)\.?\s*[:\-]?\s*'
                          r'([A-Z0-9][A-Z0-9/\-]{3,})', re.IGNORECASE)

    KEYWORDS = ["income certificate", "उत्पन्नाचा दाखला", "उत्पन्न प्रमाणपत्र", "आय प्रमाण",
                "tahsildar", "tehsildar", "तहसीलदार", "annual income", "revenue department"]

    def parse(self, ocr_text: str, ocr_confidence: float = 0.9) -> Dict[str, Any]:
        text = ocr_text or ""
        extracted: Dict[str, Any] = {}
        field_confidences: Dict[str, float] = {}

        income, strength = None, 0.0
        m = self._INCOME.search(text)
        if m:
            income, strength = m.group(1), 0.95
        else:
            m = self._RUPEES.search(text)
            if m:
                income, strength = m.group(1), 0.8
        try:
            extracted['annual_income'] = float(income.replace(",", "")) if income else None
        except ValueError:
            extracted['annual_income'] = None
        field_confidences['annual_income'] = self.calculate_confidence(
            extracted['annual_income'] is not None, strength, ocr_confidence)

        c = self._CERT_NO.search(text)
        extracted['certificate_number'] = c.group(1) if c else None
        field_confidences['certificate_number'] = self.calculate_confidence(c is not None, 0.85, ocr_confidence)

        keyword_found = _has_any(text, self.KEYWORDS)
        overall = self.weighted(field_confidences, {'annual_income': 0.75, 'certificate_number': 0.05},
                                keyword_found, 0.20)
        return self.result('income_certificate', extracted, field_confidences, overall, keyword_found,
                           "Could not read the annual income amount. Upload a clearer copy of the certificate."
                           if extracted['annual_income'] is None else None)


# --------------------------------------------------------------------------- #
# Caste certificate
# --------------------------------------------------------------------------- #
class CasteCertificateParser(DocumentParser):
    """Parser for Caste Certificates.

    **Validates: Requirement 17.5** - Caste certificate field extraction
    """

    CASTE_REGEX = r'\b(SC|ST|OBC|EWS|General|SEBC)\b'
    # Longest / most specific phrases first
    _CATEGORY_PATTERNS = [
        (r'scheduled\s+castes?|अनुसूचित\s+जाती?', 'SC'),
        (r'scheduled\s+tribes?|अनुसूचित\s+जमाती|अनुसूचित\s+जनजाति', 'ST'),
        (r'other\s+backward\s+class(?:es)?|इतर\s+मागास|अन्य\s+पिछड़ा', 'OBC'),
        (r'socially\s+(?:and|&)\s+educationally\s+backward', 'SEBC'),
        (r'special\s+backward\s+(?:category|class)|विशेष\s+मागास', 'SBC'),
        (r'economically\s+weaker\s+section|आर्थिकदृष्ट्या\s+दुर्बल', 'EWS'),
        (r'vimukta\s+jati|विमुक्त\s+जाती', 'VJ'),
        (r'nomadic\s+tribes?|भटक्या\s+जमाती', 'NT'),
        (r'\bNT\s*[-(]?\s*([BCD])\b', 'NT-{0}'),
        (r'\bVJ\s*[-(]?\s*A\b|\bVJNT\b', 'VJ'),
        (r'\bSEBC\b', 'SEBC'), (r'\bSBC\b', 'SBC'), (r'\bOBC\b', 'OBC'), (r'\bEWS\b', 'EWS'),
        (r'\bS\.?\s?C\.?\b', 'SC'), (r'\bS\.?\s?T\.?\b', 'ST'), (r'\bgeneral\b|\bopen\b', 'GENERAL'),
    ]
    _CERT_NO = re.compile(r'(?:certificate|cert\.?|sr\.?|serial|barcode|ref(?:erence)?)\s*(?:no|number|क्र)\.?\s*[:\-]?\s*'
                          r'([A-Z0-9][A-Z0-9/\-]{3,})', re.IGNORECASE)
    KEYWORDS = ["caste certificate", "जात प्रमाणपत्र", "जातीचे प्रमाणपत्र", "जाति प्रमाण", "caste",
                "community certificate", "tribe", "sub divisional officer", "उपविभागीय अधिकारी",
                "tahsildar", "tehsildar", "belongs to"]

    # Both SC and ST certificates cite "The Scheduled Castes and Scheduled Tribes
    # Orders (Amendment) Act, 1976" - drop that boilerplate before matching.
    _BOILERPLATE = re.compile(r'scheduled\s+castes?\s*(?:and|&)\s*scheduled\s+tribes?', re.IGNORECASE)

    def _find_category(self, text: str):
        text = self._BOILERPLATE.sub(" ", text)
        for pattern, label in self._CATEGORY_PATTERNS:
            m = re.search(pattern, text, re.IGNORECASE)
            if m:
                if "{0}" in label:
                    return label.format(m.group(1).upper()), 0.9
                is_phrase = not pattern.startswith(r'\b')
                return label, (0.95 if is_phrase else 0.9)
        return None, 0.0

    def parse(self, ocr_text: str, ocr_confidence: float = 0.9) -> Dict[str, Any]:
        text = ocr_text or ""
        extracted: Dict[str, Any] = {}
        field_confidences: Dict[str, float] = {}

        cat, strength = self._find_category(text)
        extracted['caste_category'] = cat
        field_confidences['caste_category'] = self.calculate_confidence(cat is not None, strength, ocr_confidence)

        c = self._CERT_NO.search(text)
        extracted['certificate_number'] = c.group(1) if c else None
        field_confidences['certificate_number'] = self.calculate_confidence(c is not None, 0.85, ocr_confidence)

        keyword_found = _has_any(text, self.KEYWORDS)
        overall = self.weighted(field_confidences, {'caste_category': 0.75, 'certificate_number': 0.05},
                                keyword_found, 0.20)
        return self.result('caste_certificate', extracted, field_confidences, overall, keyword_found,
                           "Could not find the caste category on the certificate. Upload a clearer copy."
                           if cat is None else None)


# --------------------------------------------------------------------------- #
# Marksheet & bonafide
# --------------------------------------------------------------------------- #
class MarksheetParser(DocumentParser):
    _PERCENT = re.compile(r'(\d{2}(?:\.\d{1,2})?)\s*%')
    _PERCENT_LABEL = re.compile(r'(?:percentage|percent|aggregate)\s*[:\-]?\s*(\d{2}(?:\.\d{1,2})?)', re.IGNORECASE)
    _CGPA = re.compile(r'(?:C\.?G\.?P\.?A|SGPA|GPA|CPI|SPI)\s*[:\-]?\s*(\d{1,2}\.\d{1,2})', re.IGNORECASE)
    _ROLL = re.compile(r'(?:roll|seat|enrol(?:l)?ment|prn|registration)\s*(?:no|number)?\.?\s*[:\-]?\s*'
                       r'([A-Z0-9][A-Z0-9/\-]{3,})', re.IGNORECASE)
    KEYWORDS = ["marksheet", "mark sheet", "statement of marks", "grade card", "transcript",
                "board of", "university", "result", "examination"]

    def parse(self, ocr_text: str, ocr_confidence: float = 0.9) -> Dict[str, Any]:
        text = ocr_text or ""
        extracted, fc = {}, {}
        p = self._PERCENT_LABEL.search(text) or self._PERCENT.search(text)
        g = self._CGPA.search(text)
        extracted['percentage'] = float(p.group(1)) if p else None
        extracted['cgpa'] = float(g.group(1)) if g else None
        score_found = p is not None or g is not None
        fc['score'] = self.calculate_confidence(score_found, 0.9, ocr_confidence)
        r = self._ROLL.search(text)
        extracted['roll_number'] = r.group(1) if r else None
        fc['roll_number'] = self.calculate_confidence(r is not None, 0.85, ocr_confidence)
        kw = _has_any(text, self.KEYWORDS)
        overall = self.weighted(fc, {'score': 0.6, 'roll_number': 0.2}, kw, 0.2)
        res = self.result('marksheet', extracted, fc, overall, kw, None)
        if not score_found:
            res['missing_fields'] = ['percentage/cgpa']
            res['message'] = "Could not read percentage or CGPA. Upload a clearer copy of the marksheet."
        else:
            res['missing_fields'] = [k for k in ('roll_number',) if not extracted[k]]
        return res


class BonafideParser(DocumentParser):
    KEYWORDS = ["bonafide", "bona fide", "bonafied", "is a student", "studying in", "this is to certify"]
    _INST = re.compile(r'([A-Z][A-Za-z.&\' ]{3,80}(?:College|University|Institute|School|Vidyalaya|Mahavidyalaya))')

    def parse(self, ocr_text: str, ocr_confidence: float = 0.9) -> Dict[str, Any]:
        text = ocr_text or ""
        kw = _has_any(text, self.KEYWORDS)
        inst = self._INST.search(text)
        extracted = {'institution': inst.group(1).strip() if inst else None}
        fc = {'institution': self.calculate_confidence(inst is not None, 0.85, ocr_confidence),
              'bonafide_statement': self.calculate_confidence(kw, 0.95, ocr_confidence)}
        overall = self.weighted(fc, {'bonafide_statement': 0.6, 'institution': 0.4}, False, 0.0)
        return self.result('bonafide', extracted, fc, overall, kw,
                           "Could not find the institution name on the certificate." if not inst else None)


def parse_document(doc_type: str, ocr_text: str, ocr_confidence: float = 0.9) -> Dict[str, Any]:
    """Factory function for routing text to appropriate document parser."""
    doc_type_lower = (doc_type or "").lower()
    if 'aadhaar' in doc_type_lower or 'aadhar' in doc_type_lower:
        return AadhaarParser().parse(ocr_text, ocr_confidence)
    elif 'income' in doc_type_lower:
        return IncomeCertificateParser().parse(ocr_text, ocr_confidence)
    elif 'caste' in doc_type_lower:
        return CasteCertificateParser().parse(ocr_text, ocr_confidence)
    elif 'mark' in doc_type_lower or 'transcript' in doc_type_lower:
        return MarksheetParser().parse(ocr_text, ocr_confidence)
    elif 'bonafide' in doc_type_lower:
        return BonafideParser().parse(ocr_text, ocr_confidence)
    else:
        # Default generic parser fallback: readable text -> needs manual review
        readable = len((ocr_text or "").split()) >= 5
        return {
            'document_type': doc_type,
            'extracted_fields': {'raw_text': (ocr_text or "")[:100]},
            'field_confidences': {'raw_text': ocr_confidence if readable else 0.0},
            'overall_confidence': min(ocr_confidence, 0.84) if readable else 0.0,
            'document_type_matched': False,
            'missing_fields': [] if readable else ['raw_text'],
            'message': None if readable else "No readable text found in the document.",
        }
