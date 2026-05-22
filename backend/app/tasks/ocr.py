"""
VeriDictum AI — Document OCR Celery Task
Azure Document Intelligence extraction with per-page confidence scores.
"""

import logging
from datetime import datetime, timezone

from azure.ai.formrecognizer import DocumentAnalysisClient
from azure.core.credentials import AzureKeyCredential
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.config import settings
from app.models import Document, DocumentPage, ProcessingStatus
from app.tasks.celery_app import celery_app
from app.websocket.pubsub import publish_case_event_sync

logger = logging.getLogger(__name__)


def _get_db_session() -> Session:
    engine = create_engine(settings.SYNC_DATABASE_URL)
    return Session(engine)


def _get_doc_intelligence_client() -> DocumentAnalysisClient:
    return DocumentAnalysisClient(
        endpoint=settings.AZURE_DOC_INTELLIGENCE_ENDPOINT,
        credential=AzureKeyCredential(settings.AZURE_DOC_INTELLIGENCE_KEY),
    )


@celery_app.task(
    name="app.tasks.ocr.process_document_ocr",
    bind=True,
    # Azure Document Intelligence is rate-limited; transient 429/503s should
    # back off and retry rather than fail the whole job.
    autoretry_for=(ConnectionError, TimeoutError, OSError),
    retry_backoff=True,
    retry_backoff_max=300,    # cap at 5 min — OCR is faster than transcription
    retry_jitter=True,
    max_retries=4,
    acks_late=True,
)
def process_document_ocr(self, document_id: str) -> dict:
    """
    OCR pipeline:
    1. Download document from Azure Blob
    2. Analyse with Azure Document Intelligence
    3. Extract text, confidence, bounding boxes per page
    4. Persist DocumentPage records
    5. Index text chunks in Pinecone
    """
    with _get_db_session() as db:
        try:
            doc = db.get(Document, document_id)
            if not doc:
                return {"status": "error", "message": "Document not found"}

            doc.status = ProcessingStatus.PROCESSING
            db.commit()

            # --- Download from Azure Blob ---
            from azure.storage.blob import BlobServiceClient
            blob_client = BlobServiceClient.from_connection_string(settings.AZURE_STORAGE_CONNECTION_STRING)
            container, blob_name = doc.blob_path.split("/", 1)
            blob = blob_client.get_blob_client(container=container, blob=blob_name)
            doc_data = blob.download_blob().readall()

            # --- Azure Document Intelligence ---
            client = _get_doc_intelligence_client()
            poller = client.begin_analyze_document("prebuilt-read", doc_data)
            result = poller.result()

            # --- Process pages ---
            full_text_parts = []
            total_confidence = 0.0
            word_count = 0
            has_handwriting = False

            for page in result.pages:
                page_text_parts = []
                page_confidence_sum = 0.0
                page_word_count = 0
                bounding_boxes = []

                for line in page.lines or []:
                    page_text_parts.append(line.content)

                for word in page.words or []:
                    page_confidence_sum += word.confidence if word.confidence else 0.0
                    page_word_count += 1
                    if word.bounding_polygon:
                        bounding_boxes.append({
                            "text": word.content,
                            "confidence": word.confidence,
                            "polygon": [[p.x, p.y] for p in word.bounding_polygon],
                        })

                page_text = "\n".join(page_text_parts)
                page_confidence = (page_confidence_sum / page_word_count) if page_word_count > 0 else None
                full_text_parts.append(page_text)
                word_count += page_word_count
                if page_confidence:
                    total_confidence += page_confidence

                # Check for handwritten styles
                if hasattr(page, "detected_document_type") or any(
                    getattr(w, "kind", "") == "handwriting" for w in (page.words or [])
                ):
                    has_handwriting = True

                db_page = DocumentPage(
                    document_id=doc.id,
                    page_number=page.page_number,
                    extracted_text=page_text,
                    confidence=page_confidence,
                    has_handwriting=has_handwriting,
                    bounding_boxes=bounding_boxes[:500],   # limit payload size
                )
                db.add(db_page)

            avg_confidence = total_confidence / len(result.pages) if result.pages else None
            doc.extracted_text = "\n\n--- PAGE BREAK ---\n\n".join(full_text_parts)
            doc.avg_confidence = avg_confidence
            doc.page_count = len(result.pages)
            doc.has_handwriting = has_handwriting
            doc.status = ProcessingStatus.COMPLETE
            db.commit()

            publish_case_event_sync(str(doc.case_id), "ocr_complete", {
                "document_id": document_id,
                "pages": len(result.pages),
                "status": "COMPLETE",
            })

            logger.info(f"OCR complete for document {document_id}: {len(result.pages)} pages, avg confidence {avg_confidence:.2f}")
            return {
                "status": "complete",
                "document_id": document_id,
                "pages": len(result.pages),
                "avg_confidence": avg_confidence,
            }

        except Exception as exc:
            logger.exception(f"OCR failed for document {document_id}: {exc}")
            try:
                doc.status = ProcessingStatus.FAILED
                doc.error_message = str(exc)[:1000]
                db.commit()
            except Exception:
                pass
            raise self.retry(exc=exc, countdown=30 * (self.request.retries + 1))
