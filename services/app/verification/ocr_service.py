"""OCR Service Integration for Document Text Extraction

This module provides a unified interface for OCR (Optical Character Recognition)
services, supporting multiple providers including Tesseract (for development)
and AWS Textract (for production).

Supports Requirements:
- 17.1: OCR service integration (Tesseract, AWS Textract)
- 17.2: Document image upload and OCR text extraction
- 17.7: OCR processing within 10 seconds per document
"""

import io
import os
import shutil
import asyncio
import logging
from functools import lru_cache
from typing import Dict, Any, List, Optional, Tuple
from enum import Enum
from PIL import Image, ImageOps
import pytesseract

logger = logging.getLogger(__name__)

# Common Tesseract install locations on Windows (UB Mannheim installer)
_WINDOWS_TESSERACT_PATHS = [
    r"C:\Program Files\Tesseract-OCR\tesseract.exe",
    r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
    os.path.expandvars(r"%LOCALAPPDATA%\Programs\Tesseract-OCR\tesseract.exe"),
]


class DocumentReadError(ValueError):
    """Raised when the uploaded file cannot be read (corrupt, unsupported,
    password-protected PDF, ...). The message is safe to show to the user."""


class OCRUnavailableError(RuntimeError):
    """Raised when no OCR engine is installed on the server."""


def _resolve_tesseract_cmd(explicit: Optional[str]) -> Optional[str]:
    """Find the tesseract executable: explicit setting -> PATH -> Windows defaults."""
    candidates = [explicit, os.getenv("TESSERACT_CMD")]
    for c in candidates:
        if c and os.path.isfile(c):
            return c
    on_path = shutil.which("tesseract")
    if on_path:
        return on_path
    for c in _WINDOWS_TESSERACT_PATHS:
        if c and os.path.isfile(c):
            return c
    return None


@lru_cache(maxsize=4)
def _available_tesseract_langs(cmd: str) -> Tuple[str, ...]:
    try:
        return tuple(pytesseract.get_languages(config=""))
    except Exception as e:  # pragma: no cover - depends on system install
        logger.warning(f"Could not list Tesseract languages: {e}")
        return ("eng",)


class OCRProvider(str, Enum):
    """Supported OCR providers"""
    TESSERACT = "tesseract"
    AWS_TEXTRACT = "aws_textract"


class OCRService:
    """Wrapper for OCR provider (Tesseract, AWS Textract, Google Vision)
    
    This service provides a unified interface for extracting text from document
    images with confidence scores. It supports multiple providers and can be
    configured via environment variables.
    
    Attributes:
        provider: The OCR provider to use (tesseract or aws_textract)
        tesseract_cmd: Optional path to tesseract executable
    """
    
    def __init__(
        self, 
        provider: str = OCRProvider.TESSERACT,
        tesseract_cmd: Optional[str] = None,
        aws_region: Optional[str] = None
    ):
        """Initialize OCR service with specified provider
        
        Args:
            provider: OCR provider to use ('tesseract' or 'aws_textract')
            tesseract_cmd: Path to tesseract executable (for Tesseract provider)
            aws_region: AWS region for Textract (for AWS provider)
        
        Raises:
            ValueError: If provider is not supported
        """
        if provider not in [OCRProvider.TESSERACT, OCRProvider.AWS_TEXTRACT]:
            raise ValueError(f"Unsupported OCR provider: {provider}")
        
        self.provider = provider
        self.tesseract_cmd = tesseract_cmd
        self.aws_region = aws_region or 'us-east-1'
        self._init_client()
    
    def _init_client(self):
        """Initialize the OCR provider client"""
        if self.provider == OCRProvider.TESSERACT:
            # Configure Tesseract: explicit path, PATH, or default Windows install dir
            resolved = _resolve_tesseract_cmd(self.tesseract_cmd)
            self._tesseract_path = resolved
            if resolved:
                pytesseract.pytesseract.tesseract_cmd = resolved
        elif self.provider == OCRProvider.AWS_TEXTRACT:
            # AWS Textract client will be initialized on-demand
            self._textract_client = None
    
    async def extract_text(self, image_data: bytes) -> Dict[str, Any]:
        """Extract text from document image
        
        This is the main entry point for OCR extraction. It routes to the
        appropriate provider implementation based on configuration.
        
        Args:
            image_data: Raw bytes of the document image
        
        Returns:
            Dict containing:
                - text: Extracted text content
                - confidence: Overall confidence score (0.0 to 1.0)
                - word_confidences: List of per-word confidence scores
                - provider: OCR provider used
        
        Raises:
            ValueError: If image data is invalid
            RuntimeError: If OCR extraction fails
        """
        if not image_data:
            raise ValueError("Image data cannot be empty")
        
        if self.provider == OCRProvider.TESSERACT:
            return await self._tesseract_extract(image_data)
        elif self.provider == OCRProvider.AWS_TEXTRACT:
            return await self._textract_extract(image_data)
    
    async def _tesseract_extract(self, image_data: bytes) -> Dict[str, Any]:
        """Use Tesseract OCR for text extraction
        
        Tesseract is used for development and testing. It supports multiple
        languages including English and Hindi for Indian documents.
        
        Args:
            image_data: Raw bytes of the document image
        
        Returns:
            Dict with text, confidence score, and word-level confidences
        """
        try:
            # Run Tesseract in thread pool to avoid blocking
            loop = asyncio.get_event_loop()
            result = await loop.run_in_executor(
                None, 
                self._run_tesseract, 
                image_data
            )
            return result
        except (DocumentReadError, OCRUnavailableError):
            raise
        except Exception as e:
            raise RuntimeError(f"Tesseract OCR extraction failed: {str(e)}")
    
    # ------------------------------------------------------------------ #
    # Input handling: PDFs and images
    # ------------------------------------------------------------------ #
    @staticmethod
    def _is_pdf(data: bytes) -> bool:
        return data[:1024].lstrip().startswith(b"%PDF")

    def _load_pages(self, image_data: bytes) -> Tuple[str, List[Image.Image]]:
        """Return (embedded_text, page_images) for the upload.

        * PDFs with a text layer (e.g. e-Aadhaar, digitally issued certificates)
          return their embedded text directly - no OCR needed.
        * Scanned PDFs are rendered to images for OCR.
        * PNG/JPG are opened with PIL.
        """
        if self._is_pdf(image_data):
            try:
                import pdfplumber
            except ImportError as e:
                raise DocumentReadError("PDF support is not installed on the server (pip install pdfplumber).") from e
            try:
                pdf = pdfplumber.open(io.BytesIO(image_data))
            except Exception as e:
                msg = (repr(e) + " " + repr(getattr(e, "args", ""))).lower()
                if "password" in msg or "encrypt" in msg:
                    raise DocumentReadError(
                        "This PDF is password-protected (e-Aadhaar PDFs are). "
                        "Please upload an unlocked PDF or a photo/screenshot (PNG/JPG) of the document."
                    ) from e
                raise DocumentReadError("Could not open the PDF file. It may be corrupted.") from e
            texts, images = [], []
            with pdf:
                for page in pdf.pages[:5]:  # documents are short; cap work
                    texts.append(page.extract_text() or "")
                    images.append(page.to_image(resolution=300).original.convert("RGB"))
            return "\n".join(texts).strip(), images

        try:
            img = Image.open(io.BytesIO(image_data))
            img.load()
        except Exception as e:
            raise DocumentReadError("Unsupported or corrupted file. Please upload a PDF, PNG or JPG.") from e
        return "", [img]

    @staticmethod
    def _preprocess(img: Image.Image) -> Image.Image:
        """Light clean-up that noticeably improves Tesseract on phone photos."""
        img = ImageOps.exif_transpose(img)  # respect phone rotation
        if img.mode not in ("RGB", "L"):
            img = img.convert("RGB")
        gray = ImageOps.grayscale(img)
        # Tesseract works best around 300 DPI; upscale small screenshots/photos
        w, h = gray.size
        if w < 1600:
            scale = 1600 / float(w)
            gray = gray.resize((int(w * scale), int(h * scale)), Image.LANCZOS)
        return ImageOps.autocontrast(gray)

    def _tesseract_lang(self) -> str:
        langs = _available_tesseract_langs(self._tesseract_path or "tesseract")
        return "eng+hin" if "hin" in langs else "eng"

    def _ocr_image_tesseract(self, img: Image.Image, lang: str) -> Tuple[str, List[float]]:
        text = pytesseract.image_to_string(img, lang=lang, config="--psm 3")
        data = pytesseract.image_to_data(img, lang=lang, config="--psm 3",
                                         output_type=pytesseract.Output.DICT)
        confs = []
        for word, conf in zip(data["text"], data["conf"]):
            try:
                c = float(conf)
            except (TypeError, ValueError):
                continue
            if c >= 0 and str(word).strip():
                confs.append(c / 100.0)
        return text, confs

    @staticmethod
    def _ocr_image_rapidocr(img: Image.Image) -> Tuple[str, List[float]]:
        """Pure-pip fallback engine (pip install rapidocr-onnxruntime)."""
        import numpy as np
        from rapidocr_onnxruntime import RapidOCR  # type: ignore
        engine = RapidOCR()
        result, _ = engine(np.array(img.convert("RGB")))
        lines, confs = [], []
        for _box, txt, score in (result or []):
            lines.append(txt)
            confs.append(float(score))
        return "\n".join(lines), confs

    def _run_tesseract(self, image_data: bytes) -> Dict[str, Any]:
        """Run OCR (blocking). Designed to be called in a thread pool.

        Order of preference:
          1. Embedded PDF text layer (exact, confidence 0.99)
          2. Tesseract (eng+hin if the Hindi pack is installed, else eng)
          3. RapidOCR, if installed (useful on Windows without Tesseract)
        Raises DocumentReadError / OCRUnavailableError instead of returning
        fake text, so the user gets a clear reason when something is wrong.
        """
        embedded_text, pages = self._load_pages(image_data)

        # 1. Digital PDFs: the text layer is exact
        if len(embedded_text) >= 20:
            words = [w for w in embedded_text.split() if w.strip()]
            return {
                'text': embedded_text,
                'confidence': 0.99,
                'word_confidences': [0.99] * len(words),
                'provider': OCRProvider.TESSERACT,
                'metadata': {'total_words': len(words), 'languages': 'pdf_text_layer', 'source': 'pdf_text'}
            }

        processed = [self._preprocess(p) for p in pages]
        texts: List[str] = []
        word_confidences: List[float] = []
        engine_used = None
        lang = None

        # 2. Tesseract
        if self._tesseract_path:
            lang = self._tesseract_lang()
            try:
                for img in processed:
                    t, c = self._ocr_image_tesseract(img, lang)
                    texts.append(t)
                    word_confidences.extend(c)
                engine_used = "tesseract"
            except pytesseract.TesseractNotFoundError:
                texts, word_confidences = [], []
            except pytesseract.TesseractError as e:
                logger.warning(f"Tesseract failed with lang={lang}: {e}; retrying with eng")
                texts, word_confidences, lang = [], [], "eng"
                for img in processed:
                    t, c = self._ocr_image_tesseract(img, lang)
                    texts.append(t)
                    word_confidences.extend(c)
                engine_used = "tesseract"

        # 3. RapidOCR fallback
        if engine_used is None:
            try:
                for img in processed:
                    t, c = self._ocr_image_rapidocr(img)
                    texts.append(t)
                    word_confidences.extend(c)
                engine_used = "rapidocr"
                lang = "eng"
            except ImportError:
                raise OCRUnavailableError(
                    "No OCR engine is installed on the server. Install Tesseract "
                    "(https://github.com/UB-Mannheim/tesseract/wiki on Windows, "
                    "'apt install tesseract-ocr tesseract-ocr-hin' on Linux) or "
                    "run 'pip install rapidocr-onnxruntime'."
                )

        text = "\n".join(texts).strip()
        if embedded_text:
            text = (embedded_text + "\n" + text).strip()
        overall_confidence = (
            sum(word_confidences) / len(word_confidences) if word_confidences else 0.0
        )
        return {
            'text': text,
            'confidence': overall_confidence,
            'word_confidences': word_confidences,
            'provider': OCRProvider.TESSERACT,
            'metadata': {
                'total_words': len([w for w in text.split() if w.strip()]),
                'languages': lang or 'eng',
                'engine': engine_used,
                'pages': len(pages),
            }
        }

    async def _textract_extract(self, image_data: bytes) -> Dict[str, Any]:
        """Use AWS Textract for text extraction
        
        AWS Textract is the production OCR service with higher accuracy.
        This is a placeholder implementation that will be configured with
        proper AWS credentials in production.
        
        Args:
            image_data: Raw bytes of the document image
        
        Returns:
            Dict with text, confidence score, and word-level confidences
        
        Note:
            This is a placeholder implementation. In production, proper AWS
            credentials and error handling should be configured.
        """
        try:
            # Import boto3 only when needed (not required for development)
            import boto3
            from botocore.exceptions import ClientError
            
            # Initialize Textract client if not already done
            if self._textract_client is None:
                self._textract_client = boto3.client(
                    'textract',
                    region_name=self.aws_region
                )
            
            # Run Textract in thread pool to avoid blocking
            loop = asyncio.get_event_loop()
            result = await loop.run_in_executor(
                None,
                self._run_textract,
                image_data
            )
            return result
            
        except ImportError:
            # boto3 not installed - return placeholder for development
            return {
                'text': '[AWS Textract not configured - boto3 not installed]',
                'confidence': 0.0,
                'word_confidences': [],
                'provider': OCRProvider.AWS_TEXTRACT,
                'metadata': {
                    'error': 'boto3 not installed',
                    'note': 'Install boto3 for AWS Textract support'
                }
            }
        except Exception as e:
            raise RuntimeError(f"AWS Textract extraction failed: {str(e)}")
    
    def _run_textract(self, image_data: bytes) -> Dict[str, Any]:
        """Run AWS Textract OCR (blocking operation)
        
        Args:
            image_data: Raw bytes of the document image
        
        Returns:
            Dict with extracted text and confidence scores
        """
        # Call Textract API
        response = self._textract_client.detect_document_text(
            Document={'Bytes': image_data}
        )
        
        # Extract text and confidence from response
        text_lines = []
        word_confidences = []
        
        for block in response['Blocks']:
            if block['BlockType'] == 'LINE':
                text_lines.append(block['Text'])
            elif block['BlockType'] == 'WORD':
                # Textract provides confidence as 0-100, normalize to 0.0-1.0
                confidence = block.get('Confidence', 0) / 100.0
                word_confidences.append(confidence)
        
        # Combine lines into full text
        text = '\n'.join(text_lines)
        
        # Calculate overall confidence
        overall_confidence = (
            sum(word_confidences) / len(word_confidences)
            if word_confidences
            else 0.0
        )
        
        return {
            'text': text.strip(),
            'confidence': overall_confidence,
            'word_confidences': word_confidences,
            'provider': OCRProvider.AWS_TEXTRACT,
            'metadata': {
                'total_words': len(word_confidences),
                'blocks_detected': len(response['Blocks'])
            }
        }
    
    def calculate_field_confidence(
        self, 
        field_text: str, 
        full_text: str,
        ocr_confidence: float
    ) -> float:
        """Calculate confidence score for an extracted field
        
        This method combines OCR confidence with field-specific checks to
        provide a more accurate confidence score for structured data extraction.
        
        Args:
            field_text: The extracted field value
            full_text: The full OCR text
            ocr_confidence: Overall OCR confidence score
        
        Returns:
            Confidence score between 0.0 and 1.0
        """
        if not field_text or not field_text.strip():
            return 0.0
        
        # Start with OCR confidence
        confidence = ocr_confidence
        
        # Penalize if field not found in full text
        if field_text not in full_text:
            confidence *= 0.7
        
        # Boost confidence for longer fields (more context)
        field_length = len(field_text.strip())
        if field_length > 10:
            confidence = min(1.0, confidence * 1.1)
        elif field_length < 3:
            confidence *= 0.8
        
        return max(0.0, min(1.0, confidence))


# Factory function for easy instantiation
def create_ocr_service(
    provider: str = OCRProvider.TESSERACT,
    tesseract_cmd: Optional[str] = None,
    aws_region: Optional[str] = None
) -> OCRService:
    """Factory function to create OCR service instance
    
    Args:
        provider: OCR provider to use ('tesseract' or 'aws_textract')
        tesseract_cmd: Optional path to tesseract executable
        aws_region: Optional AWS region for Textract
    
    Returns:
        Configured OCRService instance
    
    Example:
        >>> ocr = create_ocr_service('tesseract', tesseract_cmd='/usr/bin/tesseract')
        >>> result = await ocr.extract_text(image_bytes)
    """
    return OCRService(
        provider=provider,
        tesseract_cmd=tesseract_cmd,
        aws_region=aws_region
    )
