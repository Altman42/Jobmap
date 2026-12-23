/**
 * Transparency panel: what this map is (and isn't). The product's whole
 * pitch is "trustworthy signal in a noisy market" -- that only means
 * something if it's honest about which data is structured/official vs.
 * keyword-matched news, and where the known gaps are. Static content;
 * update it if the underlying pipelines change.
 */
export default function AboutPanel({ onClose }) {
  return (
    <div className="about-backdrop" onClick={onClose}>
      <div className="panel about-panel" onClick={(e) => e.stopPropagation()}>
        <button className="close-btn" onClick={onClose}>×</button>
        <div className="panel-title">About Pulsemap</div>
        <p className="about-text">
          Pulsemap tracks IT hiring and layoffs geographically, pulling from
          five kinds of sources with very different reliability -- shown
          here honestly instead of blended into one undifferentiated feed.
          That's the actual product: not just more data, but data you can
          tell the difference between.
        </p>

        <div className="about-tier">
          <span className="badge badge-green" style={{ marginRight: 6 }}>High</span>
          Hiring data from public ATS job boards (Greenhouse, Ashby, Lever and
          others) -- the same feed that powers a company's own careers page. Layoff data
          from official WARN Act filings (US mass-layoff notices). Both are
          structured, first-party sources: nobody had to interpret anything.
        </div>

        <div className="about-tier">
          <span className="badge" style={{ background: "rgba(88,166,255,0.2)", color: "#58a6ff", marginRight: 6 }}>
            Medium
          </span>
          Hiring data from schema.org/JobPosting markup embedded in a
          company's own career page (structured, but read by us rather than
          delivered through an official API), and from Adzuna's multi-country
          job aggregator (a real listing, re-published by a third party).
          Shown with a blue outline.
        </div>

        <div className="about-tier">
          <span className="badge" style={{ background: "rgba(243,156,18,0.2)", color: "#f39c12", marginRight: 6 }}>
            Low
          </span>
          Global layoff signal from news headlines (GDELT), matched by
          keyword against known company names and cities/countries -- not
          verified entity extraction. Shown with reduced opacity and an amber
          outline. Duplicate coverage of the same story collapses to one
          event per company/city/week, but the underlying match is still a
          heuristic, not a confirmed fact.
        </div>

        <div className="about-tier">
          <span className="badge" style={{ background: "rgba(255,255,255,0.15)", color: "#cfd8dd", marginRight: 6 }}>
            Demo
          </span>
          Illustrative sample data included so the map isn't empty on first
          load. Not live-scraped -- swapped out automatically once real
          ingestion pipelines have run.
        </div>

        <p className="about-text">
          The map shows postings that are open now. When a company takes one
          down it leaves the map, but its dates are kept: that history is what
          the Velocity panel is computed from. If a company's board does not
          answer, its postings are left as they were rather than counted as
          closed.
        </p>

        <p className="about-text">
          Confidence and location precision are separate things. A dot drawn
          soft and blurred, with no crisp edge, is an event we are confident
          happened but can only place to the state -- WARN filings are often
          from small towns outside the curated city list, and placing them at
          the state's centre keeps the filing rather than discarding it. The
          tooltip says so. A sharp dot means the city itself was matched.
        </p>

        <p className="about-text">
          Known limitations: geocoding matches city names against a curated
          list (~309 cities, expanding) rather than a full geocoding service.
          If the source already provides coordinates (WARN filings often do)
          those are used directly; otherwise a US filing falls back to state
          level, and anything with no resolvable location at all is dropped
          rather than guessed at. Company names are normalized heuristically
          across sources (strips "Inc.", "Corp.", etc.) -- not a verified
          entity-resolution system.
        </p>
      </div>
    </div>
  );
}
