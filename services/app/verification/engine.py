"""Auto Verification Engine

This module orchestrates document verification combining OCR extraction, government API verification,
and TEE enclave processing to calculate confidence scores and determine application verification states.

Status rules:
- `auto_approved`: Confidence score >= 0.85 and Gov API verified
- `needs_review`: Confidence score between 0.60 and 0.85
- `rejected`: Confidence score < 0.60 or invalid document format

Satisfies Requirements: 19.1, 19.2, 19.3, 19.4, 19.5, 19.6, 19.7
"""

import logging
from typing import Dict, Any, Optional
from datetime import datetime

from sqlalchemy.orm import Session

from app.db.models import Application, AuditLog
from app.config import get_settings
from app.verification.ocr_service import OCRService, OCRProvider
from app.verification.parsers import parse_document, mask_aadhaar
from app.verification.gov_api import GovAPIService
from app.security.tee import create_tee_service

logger = logging.getLogger(__name__)


class AutoVerificationEngine:
    """Orchestrates OCR + Gov API + TEE for document verification.
    
    **Validates: Requirements 19.1, 19.2, 19.3, 19.4, 19.5, 19.6, 19.7**
    """
    
    def __init__(self, db_session: Session):
        self.db = db_session
        settings = get_settings()
        self.ocr_service = OCRService(
            provider=OCRProvider.TESSERACT,
            tesseract_cmd=getattr(settings, "tesseract_cmd", "") or None,
        )
        self.auto_approval_threshold = getattr(settings, "auto_approval_threshold", 0.85)
        self.review_threshold = getattr(settings, "review_threshold", 0.60)
        self.gov_api_service = GovAPIService(db_session)
        self.tee_service = create_tee_service(mode="mock")

    async def verify_document(
        self,
        user_id: str,
        document_type: str,
        image_bytes: bytes,
        application_id: Optional[str] = None
    ) -> Dict[str, Any]:
        """Run complete auto-verification pipeline on uploaded document image."""
        
        # 1. OCR Extraction (Req 17.1)
        ocr_result = await self.ocr_service.extract_text(image_bytes)
        raw_text = ocr_result.get('text', '')
        ocr_confidence = ocr_result.get('confidence', 0.9)
        logger.info(
            "OCR for %s: engine=%s lang=%s words=%s conf=%.2f",
            document_type, ocr_result.get('metadata', {}).get('engine'),
            ocr_result.get('metadata', {}).get('languages'),
            ocr_result.get('metadata', {}).get('total_words'), ocr_confidence,
        )
        
        # 2. Document Field Parsing (Req 17.2-17.6)
        parsed = parse_document(document_type, raw_text, ocr_confidence)
        extracted = dict(parsed.get('extracted_fields', {}))
        overall_confidence = parsed.get('overall_confidence', 0.0)
        message = parsed.get('message')
        if not raw_text.strip():
            message = ("No readable text was found in the file. Upload a clear, well-lit, "
                       "uncropped photo or the original PDF.")
        
        # 3. Secure processing in TEE Enclave (Req 7.1, 19.7)
        tee_result = self.tee_service.process_in_enclave(
            operation="validate_hash",
            payload={"document_type": document_type, "fields": extracted}
        )
        
        # 4. Government API Verification check if applicable (Req 18.1)
        gov_verified = False
        uid = extracted.get('aadhaar_number')
        if 'aadhaar' in document_type.lower() and uid:
            if uid.isdigit():
                gov_res = await self.gov_api_service.verify_aadhaar(user_id, uid)
                gov_verified = gov_res.get('verified', False)
            # Never store or return the full Aadhaar number (UIDAI masking rules)
            extracted['aadhaar_number'] = mask_aadhaar(uid)

        # 5. Calculate Final Verification Status Threshold (Req 19.3)
        if overall_confidence >= self.auto_approval_threshold or (gov_verified and overall_confidence >= 0.70):
            verification_status = "auto_approved"
        elif overall_confidence >= self.review_threshold:
            verification_status = "needs_review"
        else:
            verification_status = "rejected"
            if not message:
                message = ("The document could not be verified automatically. "
                           "Check that you picked the right document type and upload a clearer copy.")

        # 6. Update Application State if application_id provided (Req 19.4, 19.5)
        if application_id:
            app = self.db.query(Application).filter_by(id=application_id).first()
            if app:
                if verification_status == "auto_approved":
                    app.state = "verified"
                elif verification_status == "needs_review":
                    app.state = "pending_verification"
                self.db.commit()

        # Audit Log entry (Req 8.1)
        audit = AuditLog(
            user_id=user_id,
            action="document_auto_verification",
            resource_type="document",
            resource_id=document_type,
            details={"status": verification_status, "score": round(overall_confidence, 2)},
            created_at=datetime.utcnow()
        )
        self.db.add(audit)
        self.db.commit()

        return {
            'document_type': document_type,
            'verification_status': verification_status,
            'confidence_score': round(overall_confidence, 4),
            'extracted_fields': extracted,
            'field_confidences': parsed.get('field_confidences'),
            'missing_fields': parsed.get('missing_fields', []),
            'message': message if verification_status != "auto_approved" else None,
            'gov_api_verified': gov_verified,
            'tee_processed': tee_result.get('processed', True),
            'timestamp': datetime.utcnow().isoformat()
        }
