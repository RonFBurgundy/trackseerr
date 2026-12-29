"""Server-side paging, search and group index for the native library lists (artists, albums, tracks).

Each list is described once (``FROM`` clause, whitelisted sorts, search columns, row mapper). The paged query and the
index share the same ``FROM ... WHERE`` fragment and the same sort expression, so the index offsets are exact for
whatever filters were applied. Sort keys come only from the whitelists below; every value is a bound parameter.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from trackseerr.library_activity import IN_PROGRESS_STATUSES
from trackseerr.library_filters import LibraryFacetFilter, facet_clauses
from trackseerr.library_track_index import FTS_TABLE, fts_match_expression
from trackseerr.list_index import SortDef, build_index, escape_like, fold_search_text, order_clause
from trackseerr.storage import Database, clean_library_name

_ALBUM_DATE = "COALESCE(NULLIF(al.release_date, ''), CAST(al.year AS TEXT))"
_IP_SQL = "(" + ", ".join(f"'{s}'" for s in IN_PROGRESS_STATUSES) + ")"

# Status bucket semantics:
# - monitored / unmonitored: tracks & albums require has_file = 1 for unmonitored (owned unmonitored
#   items, not the entire unowned catalog); artists stay a.monitored = 0.
# - collecting: "Getting it myself" (library_albums.collecting_since); takes precedence over missing, so the
#   missing buckets exclude collecting albums. Tracks: monitored, unowned tracks on a collecting album.
# - missing: monitored items with missing files, except on collecting albums.
# - upgrade / done: monitored items only (unmonitored items are never searched for upgrades).
# - active: items with in-progress downloads (unchanged).
# - upcoming: for albums & tracks, future-dated releases of monitored artists only.
# - ended: artists with end_year set (unchanged).
_COLLECTING_ALBUMS_SUBQUERY = "SELECT id FROM library_albums WHERE collecting_since IS NOT NULL AND monitored = 1"
_TRACK_UPGRADE_SUBQUERY = "SELECT track_id FROM library_files WHERE cutoff_met = 0 AND track_id IS NOT NULL"
_TRACK_STATUS_CLAUSES: dict[str, str] = {
    "monitored": "t.monitored = 1",
    "unmonitored": "t.monitored = 0 AND t.has_file = 1",
    "collecting": (
        "t.monitored = 1 AND t.has_file = 0 "
        f"AND t.album_id IN ({_COLLECTING_ALBUMS_SUBQUERY})"
    ),
    "missing": (
        "t.monitored = 1 AND t.has_file = 0 "
        f"AND (t.album_id IS NULL OR t.album_id NOT IN ({_COLLECTING_ALBUMS_SUBQUERY}))"
    ),
    "upgrade": f"t.monitored = 1 AND t.id IN ({_TRACK_UPGRADE_SUBQUERY})",
    "done": f"t.monitored = 1 AND t.has_file = 1 AND t.id NOT IN ({_TRACK_UPGRADE_SUBQUERY})",
    "active": (
        f"(t.id IN (SELECT track_id FROM active_downloads WHERE status IN {_IP_SQL} AND track_id IS NOT NULL) "
        f"OR t.album_id IN (SELECT album_id FROM active_downloads WHERE status IN {_IP_SQL} AND track_id IS NULL AND album_id IS NOT NULL))"
    ),
    "upcoming": "t.album_date > date('now') AND t.artist_id IN (SELECT id FROM library_artists WHERE monitored = 1)",
}

_ALBUM_UPGRADE_SUBQUERY = (
    "SELECT x.album_id FROM library_files f JOIN library_tracks x ON x.id = f.track_id "
    "WHERE f.cutoff_met = 0 AND x.album_id IS NOT NULL"
)
# Unary `+t.has_file = 0` disables the has_file index so SQLite drives the lookup from
# monitored/owned albums instead of scanning ~300k unowned tracks (2.3-4.4s -> 0.05-0.24s).
_ALBUM_STATUS_CLAUSES: dict[str, str] = {
    "monitored": "al.monitored = 1",
    "unmonitored": (
        "al.monitored = 0 AND al.id IN ("
        "SELECT album_id FROM library_tracks WHERE has_file = 1 AND album_id IS NOT NULL)"
    ),
    "collecting": (
        "al.collecting_since IS NOT NULL AND al.monitored = 1 AND al.id IN ("
        "SELECT album_id FROM library_tracks WHERE monitored = 1 AND +has_file = 0 AND album_id IS NOT NULL)"
    ),
    "missing": (
        "al.monitored = 1 AND al.collecting_since IS NULL AND al.id IN ("
        "SELECT t.album_id FROM library_albums y JOIN library_tracks t ON t.album_id = y.id "
        "WHERE y.monitored = 1 AND y.collecting_since IS NULL AND t.monitored = 1 AND +t.has_file = 0)"
    ),
    "upgrade": f"al.monitored = 1 AND al.id IN ({_ALBUM_UPGRADE_SUBQUERY})",
    "done": (
        "al.monitored = 1 "
        "AND al.id IN (SELECT album_id FROM library_tracks WHERE has_file = 1 AND album_id IS NOT NULL) "
        "AND al.id NOT IN (SELECT t.album_id FROM library_tracks t "
        "WHERE t.album_id IN (SELECT album_id FROM library_tracks WHERE has_file = 1 AND album_id IS NOT NULL) "
        "AND t.monitored = 1 AND +t.has_file = 0) "
        f"AND al.id NOT IN ({_ALBUM_UPGRADE_SUBQUERY})"
    ),
    "active": (
        "al.id IN (SELECT COALESCE(x.album_id, d.album_id) FROM active_downloads d "
        f"LEFT JOIN library_tracks x ON x.id = d.track_id WHERE d.status IN {_IP_SQL})"
    ),
    "upcoming": f"{_ALBUM_DATE} > date('now') AND al.artist_id IN (SELECT id FROM library_artists WHERE monitored = 1)",
}

_ARTIST_MISSING_SUBQUERY = (
    "SELECT t.artist_id FROM library_albums y JOIN library_tracks t ON t.album_id = y.id "
    "WHERE y.monitored = 1 AND y.collecting_since IS NULL AND t.monitored = 1 AND +t.has_file = 0 "
    "AND t.artist_id IS NOT NULL"
)
_ARTIST_COLLECTING_MISSING_SUBQUERY = (
    "SELECT t.artist_id FROM library_albums y JOIN library_tracks t ON t.album_id = y.id "
    "WHERE y.monitored = 1 AND y.collecting_since IS NOT NULL AND t.monitored = 1 AND +t.has_file = 0 "
    "AND t.artist_id IS NOT NULL"
)
_ARTIST_UPGRADE_SUBQUERY = (
    "SELECT x.artist_id FROM library_files f JOIN library_tracks x ON x.id = f.track_id "
    "WHERE f.cutoff_met = 0 AND x.artist_id IS NOT NULL"
)
_ARTIST_STATUS_CLAUSES: dict[str, str] = {
    "monitored": "a.monitored = 1",
    "unmonitored": "a.monitored = 0",
    "collecting": f"a.id IN ({_ARTIST_COLLECTING_MISSING_SUBQUERY})",
    "missing": f"a.monitored = 1 AND a.id IN ({_ARTIST_MISSING_SUBQUERY})",
    "upgrade": f"a.monitored = 1 AND a.id IN ({_ARTIST_UPGRADE_SUBQUERY})",
    "done": (
        "a.monitored = 1 "
        "AND a.id IN (SELECT artist_id FROM library_tracks WHERE has_file = 1 AND artist_id IS NOT NULL) "
        f"AND a.id NOT IN ({_ARTIST_MISSING_SUBQUERY}) "
        f"AND a.id NOT IN ({_ARTIST_COLLECTING_MISSING_SUBQUERY}) "
        f"AND a.id NOT IN ({_ARTIST_UPGRADE_SUBQUERY})"
    ),
    "active": (
        "a.id IN (SELECT COALESCE(x.artist_id, y.artist_id) FROM active_downloads d "
        "LEFT JOIN library_tracks x ON x.id = d.track_id "
        f"LEFT JOIN library_albums y ON y.id = COALESCE(x.album_id, d.album_id) WHERE d.status IN {_IP_SQL})"
    ),
    "upcoming": "a.id IN (SELECT artist_id FROM library_albums WHERE COALESCE(NULLIF(release_date, ''), CAST(year AS TEXT)) > date('now'))",
    "ended": "a.end_year IS NOT NULL",
}


@dataclass(frozen=True)
class LibraryListSpec:
    select: str
    frm: str
    tiebreak: str
    sorts: dict[str, SortDef]
    default_sort: str
    clean_columns: tuple[str, ...]  # persisted folded cleaned-name columns, matched against the cleaned query
    raw_columns: tuple[str, ...]  # persisted folded raw-name columns, matched against the query as typed
    monitored_column: str
    filter_columns: dict[str, str]  # filter name -> column
    mapper: Callable[[Database], Callable[[Any], dict[str, Any]]]
    has_file_column: Optional[str] = None  # SQL 0/1 expression behind the ``has_file`` filter
    fts_table: Optional[str] = None  # trigram search table keyed by the list's rowid (tracks only)
    base_frm: Optional[str] = None  # ``frm`` without its joins; each join below is added only when the query reads it
    joins: tuple[tuple[str, str], ...] = ()  # (alias, LEFT JOIN clause), looked for in WHERE and ORDER BY
    status_clauses: dict[str, str] = field(default_factory=dict)
    base_clause: Optional[str] = None


# Credited-only/compilation artists (from library_track_artists) have no owned albums or tracks;
# keep them in library_artists for song credits, but hide them from artist lists and stats.
# Correlated EXISTS preserves idx_lib_artists_sort_name index scans (uncorrelated IN triggers TEMP B-TREE).
ARTIST_HAS_CONTENT_CLAUSE = (
    "(EXISTS (SELECT 1 FROM library_albums al WHERE al.artist_id = a.id)"
    " OR EXISTS (SELECT 1 FROM library_tracks t WHERE t.artist_id = a.id))"
)


LIBRARY_LISTS: dict[str, LibraryListSpec] = {
    "artists": LibraryListSpec(
        select="SELECT a.*",
        frm="FROM library_artists a",
        tiebreak="a.id",
        sorts={
            "name": SortDef("a.sort_name", "name"),
            "added_at": SortDef("a.created_at", "event"),
            "album_count": SortDef(
                "(SELECT COUNT(*) FROM library_albums x WHERE x.artist_id = a.id)", "count", "albums"
            ),
            "formed": SortDef("COALESCE(CAST(a.begin_year AS TEXT), '')", "date"),
            # Stored fame score (0-100); NULL (unknown) already sorts below every score, so no COALESCE is needed
            # and the index groups keep a clean "Unknown" bucket instead of a fake -1 value.
            "popularity": SortDef("a.fame", "count", "popularity"),
            "genre": SortDef("COALESCE(NULLIF(LOWER(TRIM(COALESCE(a.genres, ''))), ''), '~')", "name"),
        },
        default_sort="name",
        clean_columns=("a.search_clean",),
        raw_columns=("a.search_text",),
        monitored_column="a.monitored",
        filter_columns={},
        mapper=lambda db: db._map_library_artist,
        # Unary + on hf.has_file stops SQLite from using idx_lib_tracks_hf_duration instead of idx_lib_tracks_artist.
        has_file_column="(EXISTS (SELECT 1 FROM library_tracks hf WHERE hf.artist_id = a.id AND +hf.has_file = 1))",
        status_clauses=_ARTIST_STATUS_CLAUSES,
        base_clause=ARTIST_HAS_CONTENT_CLAUSE,
    ),
    "albums": LibraryListSpec(
        select="SELECT al.*",
        frm="FROM library_albums al LEFT JOIN library_artists ar ON ar.id = al.artist_id",
        tiebreak="al.id",
        sorts={
            "title": SortDef("al.sort_title", "name"),
            "artist": SortDef("COALESCE(ar.sort_name, '')", "name"),
            "release_date": SortDef(_ALBUM_DATE, "date"),
            "added_at": SortDef("al.created_at", "event"),
            "popularity": SortDef("ar.fame", "count", "popularity"),
        },
        default_sort="title",
        clean_columns=("al.search_clean", "ar.search_clean"),
        raw_columns=("al.search_text", "ar.search_text"),
        monitored_column="al.monitored",
        filter_columns={"artist_id": "al.artist_id"},
        mapper=lambda db: db._map_library_album,
        # Uncorrelated IN is built once; correlated EXISTS gets planned on idx_lib_tracks_hf_size and scans every owned track per album. IS NOT NULL keeps NOT IN (= 0) semantics correct.
        has_file_column="(al.id IN (SELECT hf.album_id FROM library_tracks hf WHERE hf.has_file = 1 AND hf.album_id IS NOT NULL))",
        base_frm="FROM library_albums al",
        joins=(
            ("ar", "LEFT JOIN library_artists ar ON ar.id = al.artist_id"),
        ),
        status_clauses=_ALBUM_STATUS_CLAUSES,
    ),
    "tracks": LibraryListSpec(
        select="SELECT t.*",
        frm=(
            "FROM library_tracks t LEFT JOIN library_albums al ON al.id = t.album_id "
            "LEFT JOIN library_artists ar ON ar.id = t.artist_id"
        ),
        tiebreak="t.id",
        sorts={
            "title": SortDef("t.sort_title", "name"),
            "artist": SortDef(
                "t.artist_sort",
                "name",
                then=("t.album_date", "t.album_sort", "t.album_id", "t.disc_number", "t.track_number"),
            ),
            "album": SortDef("t.album_sort", "name", then=("t.album_id", "t.disc_number", "t.track_number")),
            "added_at": SortDef("t.created_at", "event"),
            "size_bytes": SortDef("t.max_size_bytes", "size"),
            "year": SortDef(
                "t.album_date",
                "date",
                then=("t.album_sort", "t.album_id", "t.disc_number", "t.track_number"),
                nulls_last=True,
            ),
            "duration": SortDef("t.duration_seconds", "count", "seconds"),
            "popularity": SortDef("ar.fame", "count", "popularity"),
        },
        default_sort="title",
        clean_columns=("t.search_clean", "al.search_clean", "ar.search_clean"),
        raw_columns=("t.search_text", "al.search_text", "ar.search_text"),
        monitored_column="t.monitored",
        filter_columns={"artist_id": "t.artist_id", "album_id": "t.album_id"},
        mapper=lambda db: db._map_library_track,
        has_file_column="t.has_file",
        fts_table=FTS_TABLE,
        base_frm="FROM library_tracks t",
        joins=(
            ("al", "LEFT JOIN library_albums al ON al.id = t.album_id"),
            ("ar", "LEFT JOIN library_artists ar ON ar.id = t.artist_id"),
        ),
        status_clauses=_TRACK_STATUS_CLAUSES,
    ),
}


def sort_keys(kind: str) -> tuple[str, ...]:
    return tuple(LIBRARY_LISTS[kind].sorts)


def default_sort_key(kind: str) -> str:
    return LIBRARY_LISTS[kind].default_sort


def _search_clause(spec: LibraryListSpec, text: str) -> tuple[str, list[Any]]:
    """The ``(sql, params)`` matching ``text`` against the list's folded search columns.

    Matching is accent- and case-insensitive: the columns hold ``fold_search_text`` output persisted at write time
    (migration v35 / the upsert paths), so only the needle is folded here and there is no per-row UDF. The cleaned form
    (punctuation stripped) widens a search; skip it when the user typed a LIKE wildcard character, which must match
    literally and would otherwise vanish from the cleaned text. Lists with a trigram table (tracks) answer needles of
    three or more characters from it, which returns exactly the rows the LIKE form would.
    """
    clean = "" if any(ch in text for ch in "%_\\") else clean_library_name(text)
    clean_needle = fold_search_text(clean) if clean else None
    raw_needle = fold_search_text(text)
    if spec.fts_table is not None:
        match = fts_match_expression(clean_needle, raw_needle)
        if match is not None:
            return f"t.rowid IN (SELECT rowid FROM {spec.fts_table} WHERE {spec.fts_table} MATCH ?)", [match]
    likes: list[str] = []
    params: list[Any] = []
    if clean_needle:
        for column in spec.clean_columns:
            likes.append(f"{column} LIKE ? ESCAPE '\\'")
            params.append(f"%{escape_like(clean_needle)}%")
    for column in spec.raw_columns:
        likes.append(f"{column} LIKE ? ESCAPE '\\'")
        params.append(f"%{escape_like(raw_needle)}%")
    return "(" + " OR ".join(likes) + ")", params


def _where(
    spec: LibraryListSpec,
    query: Optional[str],
    monitored_only: bool,
    filters: dict[str, Optional[str]],
    facets: Optional[LibraryFacetFilter] = None,
    kind: Optional[str] = None,
    has_file: Optional[bool] = None,
    status: Optional[str] = None,
) -> tuple[str, list[Any]]:
    clauses: list[str] = []
    params: list[Any] = []
    if spec.base_clause is not None:
        clauses.append(spec.base_clause)
    if monitored_only:
        clauses.append(f"{spec.monitored_column} = 1")
    if has_file is not None and spec.has_file_column is not None:
        # Inlined literal (not a bound parameter) so the planner can match the (has_file, <sort>, id) indexes.
        clauses.append(f"{spec.has_file_column} = {1 if has_file else 0}")
    if status is not None:
        status_clause = spec.status_clauses.get(status)
        if status_clause is None:
            raise ValueError(f"Unknown status filter {status!r} for {kind or 'library'}")
        clauses.append(status_clause)
    for name, value in filters.items():
        column = spec.filter_columns.get(name)
        if column is not None and value:
            clauses.append(f"{column} = ?")
            params.append(str(value))
    if facets is not None and not facets.is_empty() and kind is not None:
        facet_c, facet_p = facet_clauses(facets, kind)
        clauses.extend(facet_c)
        params.extend(facet_p)
    text = (query or "").strip()
    if text:
        search_sql, search_params = _search_clause(spec, text)
        clauses.append(search_sql)
        params.extend(search_params)
    return (" WHERE " + " AND ".join(clauses)) if clauses else "", params


def _from(spec: LibraryListSpec, where: str, sort: SortDef, extra_sql: str = "") -> str:
    """The ``FROM`` clause, joining only the tables a filter, the search, the sort or ``extra_sql`` actually reads.

    SQLite does not eliminate the unused LEFT JOINs of the tracks list, and carrying them made every count and page
    walk three tables for no reason.
    """
    if spec.base_frm is None:
        return spec.frm
    touched = where + " " + sort.expr + " " + extra_sql
    needed = [clause for alias, clause in spec.joins if re.search(rf"\b{alias}\.", touched)]
    return " ".join([spec.base_frm, *needed])


def page_queries(
    kind: str,
    page: int,
    page_size: int,
    sort_key: str,
    sort_dir: str,
    query: Optional[str] = None,
    monitored_only: bool = False,
    filters: Optional[dict[str, Optional[str]]] = None,
    facets: Optional[LibraryFacetFilter] = None,
    has_file: Optional[bool] = None,
    status: Optional[str] = None,
) -> tuple[tuple[str, list[Any]], tuple[str, list[Any]]]:
    """``((page_sql, params), (count_sql, params))`` for one page of ``kind``."""
    spec = LIBRARY_LISTS[kind]
    sort = spec.sorts[sort_key]  # KeyError for an unknown key: the route validates against the whitelist first
    where, params = _where(
        spec, query, monitored_only, filters or {}, facets=facets, kind=kind, has_file=has_file, status=status
    )
    order = order_clause(sort, sort_dir, spec.tiebreak, nulls_last=bool(has_file is True and sort.nulls_last))
    offset = (int(page) - 1) * int(page_size)
    frm = _from(spec, where, sort)
    page_sql = f"{spec.select} {frm}{where} {order} LIMIT ? OFFSET ?"
    return (page_sql, [*params, int(page_size), offset]), (f"SELECT COUNT(*) {frm}{where}", params)


def page_library(
    db: Database,
    kind: str,
    page: int,
    page_size: int,
    sort_key: str,
    sort_dir: str,
    query: Optional[str] = None,
    monitored_only: bool = False,
    filters: Optional[dict[str, Optional[str]]] = None,
    facets: Optional[LibraryFacetFilter] = None,
    has_file: Optional[bool] = None,
    status: Optional[str] = None,
) -> tuple[list[dict[str, Any]], int]:
    """One page of ``kind`` (``artists``/``albums``/``tracks``) plus the filtered total."""
    (page_sql, page_params), (count_sql, count_params) = page_queries(
        kind,
        page,
        page_size,
        sort_key,
        sort_dir,
        query,
        monitored_only,
        filters,
        facets=facets,
        has_file=has_file,
        status=status,
    )
    mapper = LIBRARY_LISTS[kind].mapper(db)
    # The lock covers only the two statements; row mapping (and everything after) runs without blocking other users.
    with db.reader() as conn:
        total = conn.execute(count_sql, count_params).fetchone()[0]
        rows = conn.execute(page_sql, page_params).fetchall()
    return [mapper(row) for row in rows], int(total)


def index_library(
    db: Database,
    kind: str,
    sort_key: str,
    sort_dir: str,
    query: Optional[str] = None,
    monitored_only: bool = False,
    filters: Optional[dict[str, Optional[str]]] = None,
    facets: Optional[LibraryFacetFilter] = None,
    has_file: Optional[bool] = None,
    status: Optional[str] = None,
) -> tuple[int, list[dict[str, Any]]]:
    """``(total, groups)`` for the same ordering and filters ``page_library`` uses."""
    spec = LIBRARY_LISTS[kind]
    sort = spec.sorts[sort_key]
    where, params = _where(
        spec, query, monitored_only, filters or {}, facets=facets, kind=kind, has_file=has_file, status=status
    )
    with db.reader() as conn:
        return build_index(
            conn,
            f"{_from(spec, where, sort)}{where}",
            params,
            sort,
            sort_dir,
            nulls_last=bool(has_file is True and sort.nulls_last),
        )


LITE_CAP = 60_000

_LITE_SELECTS: dict[str, str] = {
    "artists": "SELECT a.id, a.name",
    "albums": "SELECT al.id, al.title, ar.name",
    "tracks": "SELECT t.id, t.title, ar.name, al.title",
}


def _format_lite_row(kind: str, row: Any) -> list[str]:
    row_id = str(row[0])
    title = str(row[1] or "")
    if kind == "artists":
        return [row_id, title, ""]
    if kind == "albums":
        return [row_id, title, str(row[2] or "")]
    artist = str(row[2] or "")
    album = str(row[3] or "")
    subtitle = f"{artist} · {album}" if artist and album else (artist or album)
    return [row_id, title, subtitle]


def lite_library(
    db: Database,
    kind: str,
    sort_key: str,
    sort_dir: str,
    query: Optional[str] = None,
    monitored_only: bool = False,
    filters: Optional[dict[str, Optional[str]]] = None,
    facets: Optional[LibraryFacetFilter] = None,
    has_file: Optional[bool] = None,
    status: Optional[str] = None,
    cap: int = LITE_CAP,
) -> tuple[int, list[list[str]], bool]:
    """``(total, rows, capped)`` of compact ``[id, title, subtitle]`` rows in the exact order of ``page_library``."""
    spec = LIBRARY_LISTS[kind]
    sort = spec.sorts[sort_key]
    where, params = _where(
        spec, query, monitored_only, filters or {}, facets=facets, kind=kind, has_file=has_file, status=status
    )
    order = order_clause(sort, sort_dir, spec.tiebreak, nulls_last=bool(has_file is True and sort.nulls_last))
    select_sql = _LITE_SELECTS[kind]
    frm = _from(spec, where, sort, extra_sql=select_sql)
    lite_sql = f"{select_sql} {frm}{where} {order} LIMIT ?"
    count_sql = f"SELECT COUNT(*) {_from(spec, where, sort)}{where}"
    with db.reader() as conn:
        raw_rows = conn.execute(lite_sql, [*params, int(cap) + 1]).fetchall()
        capped = len(raw_rows) > cap
        if capped:
            raw_rows = raw_rows[:cap]
            total = int(conn.execute(count_sql, params).fetchone()[0])
        else:
            total = len(raw_rows)
    return total, [_format_lite_row(kind, row) for row in raw_rows], capped
