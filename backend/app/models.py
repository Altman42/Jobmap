from datetime import datetime
from sqlalchemy import Column, Integer, String, Float, DateTime, Text, Index
from .database import Base


class Event(Base):
    """
    One row = one labor-market signal: a hiring push or a layoff,
    tied to a company and a point on the map.

    kind        "hiring" | "layoff"
    confidence  "high"   -> structured source (company ATS API, official WARN filing)
                "medium" -> aggregator with light normalization
                "low"    -> news/LLM-extracted, unverified
    """
    __tablename__ = "events"

    id = Column(Integer, primary_key=True, index=True)
    kind = Column(String(16), nullable=False, index=True)  # hiring | layoff

    company = Column(String(200), nullable=False, index=True)
    title = Column(String(300), nullable=True)          # job title, or layoff headline
    headcount = Column(Integer, nullable=True)           # affected/open headcount if known

    city = Column(String(120), nullable=True, index=True)
    region = Column(String(120), nullable=True)          # state/province
    country = Column(String(80), nullable=True, index=True)
    lat = Column(Float, nullable=True)
    lon = Column(Float, nullable=True)
    # How precisely lat/lon actually locate this event: "city" (a real city
    # match), "state" (only the state was resolvable, so the point is a state
    # centroid), or "country".
    #
    # This exists because the honest alternative to dropping a filing is
    # keeping it at lower precision -- and a project whose whole pitch is
    # explicit confidence tiers cannot then quietly draw a state centroid as
    # if it were a street address. Nullable: rows written before this column
    # existed have unknown precision, and claiming "city" for them would be
    # a guess.
    location_precision = Column(String(16), nullable=True, index=True)

    event_date = Column(DateTime, nullable=True, index=True)
    ingested_at = Column(DateTime, default=datetime.utcnow)

    # --- posting lifecycle ------------------------------------------------
    # The schema originally could only say "this posting exists". It could
    # never say "it disappeared" -- re-running ingestion just skipped a
    # known dedupe_key and moved on. That threw away the single most
    # valuable signal here: a company's postings quietly vanishing en masse
    # is a leading indicator of a hiring freeze, weeks before any
    # announcement. It's also the one dataset that cannot be bought
    # retroactively -- only accumulated -- so every run that didn't record
    # it was a permanently lost day.
    #
    # first_seen_at  the run that first observed this posting
    # last_seen_at   the most recent run that still observed it
    # closed_at      when a run should have seen it and didn't (NULL = open)
    first_seen_at = Column(DateTime, nullable=True)
    last_seen_at = Column(DateTime, nullable=True, index=True)
    closed_at = Column(DateTime, nullable=True, index=True)

    source_name = Column(String(120), nullable=False)    # e.g. "greenhouse", "warn_ca", "layoffs.fyi"
    source_url = Column(Text, nullable=True)
    confidence = Column(String(16), nullable=False, default="medium")
    raw_snippet = Column(Text, nullable=True)            # short excerpt for transparency

    # dedupe key so re-running ingestion doesn't create duplicates
    dedupe_key = Column(String(500), unique=True, index=True)

    __table_args__ = (
        Index("ix_events_kind_date", "kind", "event_date"),
        Index("ix_events_lat_lon", "lat", "lon"),  # speeds up bbox/viewport queries as volume grows
        Index("ix_events_source_name", "source_name"),  # /api/meta groups by this on every request
        # The stale-close pass and every "currently open" query filter on
        # exactly this pair.
        Index("ix_events_source_closed", "source_name", "closed_at"),
    )


class IngestionRun(Base):
    """
    One row = one execution of one ingestion pipeline.

    Until this existed there was no record anywhere of when a pipeline last
    ran, whether it succeeded, or how much it brought in -- the only evidence
    was whatever scrolled past in a terminal. That's fine while a human runs
    each fetcher by hand and watches the output; it stops being fine the
    moment ingestion runs unattended on a schedule, because a pipeline that
    silently started failing three weeks ago looks exactly like one that
    legitimately found nothing new.

    Deliberately records failures too (status="error" plus the message),
    not just successes -- a freshness display that only knows about
    successful runs would show a confidently stale timestamp rather than
    signalling that something is broken.
    """
    __tablename__ = "ingestion_runs"

    id = Column(Integer, primary_key=True, index=True)
    source_name = Column(String(120), nullable=False, index=True)  # matches Event.source_name

    started_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    finished_at = Column(DateTime, nullable=True)

    status = Column(String(16), nullable=False, default="running")  # running | ok | error
    inserted = Column(Integer, nullable=True)
    skipped = Column(Integer, nullable=True)
    error = Column(Text, nullable=True)

    __table_args__ = (
        # /api/meta's "latest run per source" lookup
        Index("ix_ingestion_runs_source_started", "source_name", "started_at"),
    )
