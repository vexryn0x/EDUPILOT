"""Unit tests for Document Parsers and Auto Verification Engine

Validates: Requirements 17.2-17.6, 18.1-18.7, 19.1-19.7
"""

import pytest
from unittest.mock import Mock, patch
from datetime import datetime

from app.verification.parsers import AadhaarParser, IncomeCertificateParser, CasteCertificateParser, parse_document
from app.verification.gov_api import GovAPIService
from app.verification.engine import AutoVerificationEngine
from app.db.models import ConsentRecord, Application, AuditLog


@pytest.fixture
def mock_db():
    return Mock()


def test_aadhaar_parser():
    parser = AadhaarParser()
    text = "Government of India\nAadhaar No: 2345 6789 0123\nDOB: 15/08/2000"
    res = parser.parse(text, ocr_confidence=0.95)
    
    assert res['extracted_fields']['aadhaar_number'] == "234567890123"
    assert res['extracted_fields']['dob'] == "15/08/2000"
    assert res['overall_confidence'] > 0.8


def test_income_certificate_parser():
    parser = IncomeCertificateParser()
    text = "Annual Income: ₹ 150,000"
    res = parser.parse(text, ocr_confidence=0.90)
    
    assert res['extracted_fields']['annual_income'] == 150000.0
    assert res['overall_confidence'] > 0.8


def test_caste_certificate_parser():
    parser = CasteCertificateParser()
    text = "Certified that applicant belongs to OBC category"
    res = parser.parse(text, ocr_confidence=0.90)
    
    assert res['extracted_fields']['caste_category'] == "OBC"
    assert res['overall_confidence'] > 0.8


@pytest.mark.asyncio
async def test_gov_api_service_with_consent(mock_db):
    consent = Mock(spec=ConsentRecord)
    mock_db.query.return_value.filter.return_value.first.return_value = consent
    
    service = GovAPIService(mock_db)
    res = await service.verify_aadhaar("user-123", "234567890123")
    
    assert res['status'] == "verified"
    assert res['verified'] is True
    assert mock_db.add.called


@pytest.mark.asyncio
async def test_gov_api_service_without_consent(mock_db):
    mock_db.query.return_value.filter.return_value.first.return_value = None
    
    service = GovAPIService(mock_db)
    res = await service.verify_aadhaar("user-123", "234567890123")
    
    assert res['status'] == "failed"
    assert res['reason'] == "user_consent_required"


@pytest.mark.asyncio
async def test_auto_verification_engine(mock_db):
    app = Mock(spec=Application)
    app.id = "app-100"
    app.state = "draft"
    
    mock_db.query.return_value.filter_by.return_value.first.return_value = app
    
    engine = AutoVerificationEngine(mock_db)
    
    # Mock OCR and Gov API response
    with patch.object(engine.ocr_service, 'extract_text') as mock_ocr, \
         patch.object(engine.gov_api_service, 'verify_aadhaar') as mock_gov:
        
        mock_ocr.return_value = {
            'text': "Aadhaar Card: 2345 6789 0123\nDOB: 15/08/2000",
            'confidence': 0.95
        }
        mock_gov.return_value = {'verified': True, 'status': 'verified'}
        
        res = await engine.verify_document(
            user_id="user-123",
            document_type="aadhaar",
            image_bytes=b"fake_image_data",
            application_id="app-100"
        )
        
        assert res['verification_status'] in ["auto_approved", "needs_review"]
        assert res['gov_api_verified'] is True
        assert app.state in ["verified", "pending_verification"]


# --------------------------------------------------------------------------- #
# Real-world OCR text (noisy, Hindi labels, masked numbers, VID lines)
# --------------------------------------------------------------------------- #
from app.verification.parsers import verhoeff_valid, mask_aadhaar


def test_verhoeff_checksum():
    assert verhoeff_valid("491873625102")
    assert not verhoeff_valid("491873625103")


def test_aadhaar_parser_noisy_hindi_ocr():
    text = "भारत सरकार\nRahul Sharma\nजन्म तिथि/DOB: 15-08-2003\nपुरुष/ MALE\n4918 7362 51O2"
    res = AadhaarParser().parse(text, ocr_confidence=0.7)
    assert res['extracted_fields']['aadhaar_number'] == "491873625102"
    assert res['extracted_fields']['dob'] == "15/08/2003"
    assert res['overall_confidence'] >= 0.85


def test_aadhaar_parser_ignores_vid_and_masked():
    text = "VID : 9123 4567 8901 2345\nXXXX XXXX 5102"
    res = AadhaarParser().parse(text, ocr_confidence=0.9)
    assert res['extracted_fields']['aadhaar_number'] == "XXXXXXXX5102"


def test_aadhaar_parser_no_number_gives_message():
    res = AadhaarParser().parse("Sample Document Text\nName: Test User", 0.95)
    assert res['extracted_fields']['aadhaar_number'] is None
    assert res['message']


def test_mask_aadhaar():
    assert mask_aadhaar("491873625102") == "XXXX XXXX 5102"


def test_caste_parser_st_with_boilerplate():
    text = ("The Scheduled Castes and Scheduled Tribes Orders (Amendment) Act 1976 "
            "... belongs to Scheduled Tribe")
    assert CasteCertificateParser().parse(text, 0.8)['extracted_fields']['caste_category'] == "ST"


def test_caste_parser_maharashtra_nt():
    res = CasteCertificateParser().parse("Caste Certificate ... belongs to NT (C) category", 0.8)
    assert res['extracted_fields']['caste_category'] == "NT-C"


def test_income_parser_rupee_format():
    res = IncomeCertificateParser().parse("Income Certificate\nAnnual income is Rs. 1,45,000/-", 0.8)
    assert res['extracted_fields']['annual_income'] == 145000.0
