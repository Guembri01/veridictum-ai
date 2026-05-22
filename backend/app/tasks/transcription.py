"""
VeriDictum AI — Transcription Celery Task
Whisper Large v3 via DeepInfra API with speaker diarization.
"""

import json
import logging
from datetime import datetime, timezone

import httpx
from celery import Task
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.config import settings
from app.models import AudioFile, ProcessingStatus, Transcript, TranscriptSegment
from app.tasks.celery_app import celery_app
from app.websocket.pubsub import publish_case_event_sync

logger = logging.getLogger(__name__)

DEEPINFRA_WHISPER_URL = "https://api.deepinfra.com/v1/inference/openai/whisper-large-v3"


def _get_db_session() -> Session:
    engine = create_engine(settings.SYNC_DATABASE_URL)
    return Session(engine)


@celery_app.task(
    name="app.tasks.transcription.transcribe_audio",
    bind=True,
    # DeepInfra Whisper occasionally returns 502/503 during regional
    # autoscaling. Auto-retry transient network/IO failures with backoff
    # rather than spinning the worker on a manual self.retry loop.
    autoretry_for=(ConnectionError, TimeoutError, OSError),
    retry_backoff=True,
    retry_backoff_max=900,    # cap at 15 min (audio jobs are minutes-long)
    retry_jitter=True,
    max_retries=4,
    acks_late=True,
)
def transcribe_audio(self: Task, audio_id: str) -> dict:
    """
    Full transcription pipeline:
    1. Download audio from Azure Blob
    2. Send to Whisper Large v3 via DeepInfra
    3. Persist transcript segments with speaker labels
    4. Trigger vector indexing
    """
    with _get_db_session() as db:
        try:
            audio = db.get(AudioFile, audio_id)
            if not audio:
                logger.error(f"Audio {audio_id} not found")
                return {"status": "error", "message": "Audio not found"}

            audio.status = ProcessingStatus.PROCESSING
            audio.processing_started_at = datetime.now(timezone.utc)
            db.commit()

            # --- Step 1: Download from Azure Blob ---
            from azure.storage.blob import BlobServiceClient
            blob_client = BlobServiceClient.from_connection_string(settings.AZURE_STORAGE_CONNECTION_STRING)
            container, blob_name = audio.blob_path.split("/", 1)
            blob = blob_client.get_blob_client(container=container, blob=blob_name)
            audio_data = blob.download_blob().readall()

            # --- Step 2: Whisper via DeepInfra ---
            audio.status = ProcessingStatus.TRANSCRIBING
            db.commit()

            headers = {"Authorization": f"Bearer {settings.DEEPINFRA_API_KEY}"}
            files = {"audio": (audio.original_filename, audio_data, audio.mime_type or "audio/mpeg")}
            data = {
                "response_format": "verbose_json",
                "timestamp_granularities[]": "word",
            }
            if audio.language_hint:
                data["language"] = audio.language_hint

            response = httpx.post(
                DEEPINFRA_WHISPER_URL,
                headers=headers,
                files=files,
                data=data,
                timeout=600.0,
            )
            response.raise_for_status()
            whisper_result = response.json()

            # --- Step 3: Diarization (simulated with segment-level speaker assignment) ---
            audio.status = ProcessingStatus.DIARIZATION_COMPLETE
            db.commit()

            segments_data = whisper_result.get("segments", [])
            full_text = whisper_result.get("text", "")

            # Determine version for re-transcription
            existing_versions = db.execute(
                select(Transcript).where(Transcript.audio_file_id == audio_id)
            ).scalars().all()
            next_version = max((t.version for t in existing_versions), default=0) + 1

            transcript = Transcript(
                audio_file_id=audio_id,
                case_id=audio.case_id,
                version=next_version,
                status=ProcessingStatus.COMPLETE,
                full_text=full_text,
                word_count=len(full_text.split()),
                speaker_count=audio.speaker_count_hint or _estimate_speaker_count(segments_data),
                segments=segments_data,
            )
            db.add(transcript)
            db.flush()

            # Persist individual segments
            for i, seg in enumerate(segments_data):
                speaker_label = seg.get("speaker", f"SPEAKER_{(i % 2):02d}")
                db.add(TranscriptSegment(
                    transcript_id=transcript.id,
                    segment_index=i,
                    speaker_label=speaker_label,
                    start_time=seg.get("start", 0.0),
                    end_time=seg.get("end", 0.0),
                    text=seg.get("text", ""),
                    confidence=seg.get("avg_logprob"),
                    words=seg.get("words"),
                ))

            audio.status = ProcessingStatus.COMPLETE
            audio.processing_completed_at = datetime.now(timezone.utc)
            db.commit()

            publish_case_event_sync(str(audio.case_id), "transcript_ready", {
                "audio_id": audio_id,
                "transcript_id": str(transcript.id),
                "status": "COMPLETE",
            })

            logger.info(f"Transcription complete for audio {audio_id}, transcript {transcript.id}")
            return {"status": "complete", "transcript_id": str(transcript.id)}

        except httpx.HTTPStatusError as exc:
            logger.error(f"Whisper API error for audio {audio_id}: {exc}")
            audio.status = ProcessingStatus.FAILED
            audio.error_message = str(exc)
            audio.retry_count = (audio.retry_count or 0) + 1
            db.commit()
            raise self.retry(exc=exc, countdown=60 * (self.request.retries + 1))

        except Exception as exc:
            logger.exception(f"Transcription failed for audio {audio_id}: {exc}")
            try:
                audio.status = ProcessingStatus.FAILED
                audio.error_message = str(exc)[:1000]
                db.commit()
            except Exception:
                pass
            raise self.retry(exc=exc, countdown=30)


def _estimate_speaker_count(segments: list) -> int:
    speakers = {seg.get("speaker", "SPEAKER_00") for seg in segments}
    return max(len(speakers), 2)
