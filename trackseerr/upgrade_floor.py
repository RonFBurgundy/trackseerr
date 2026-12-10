"""Shared upgrade score floor calculation for backlog search and download import."""

from __future__ import annotations

from trackseerr.decision_engine import upgrade_floor
from trackseerr.models import QualityProfile
from trackseerr.quality import evaluate_release, parse_release_title
from trackseerr.storage import Database


def current_upgrade_floor(
    db: Database,
    prof: QualityProfile,
    current_quality: str,
    *,
    request_id: str | None = None,
    track_id: str | None = None,
    album_id: str | None = None,
    artist_tags: list[str] | None = None,
) -> int:
    """Upgrade floor for the file currently held. The current file is scored from the release title it was imported
    from (download history) so its format score is real; when that title is unknown (or no longer matches the stored
    quality) only a better quality tier counts as an upgrade, so a same-tier candidate is never re-grabbed in a loop.
    ``artist_tags`` scope tag-restricted release profiles exactly as they do for the candidate being compared."""
    bare = parse_release_title(current_quality)
    if bare.quality == "Unknown":
        bare.quality = current_quality
    title = db.get_imported_release_title(request_id=request_id, track_id=track_id, album_id=album_id)
    if title:
        titled = parse_release_title(title)
        if titled.quality in {current_quality, bare.quality}:
            return upgrade_floor(evaluate_release(titled, prof, artist_tags=artist_tags), prof)
    return upgrade_floor(evaluate_release(bare, prof, artist_tags=artist_tags), prof, title_known=False)
