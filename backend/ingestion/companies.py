"""
Tracked companies and their public ATS board identifiers.

Many tech companies expose their job listings through a public,
no-auth-required JSON API on their Applicant Tracking System:

  Greenhouse: https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=false
  Lever:      https://api.lever.co/v0/postings/{slug}?mode=json

These are the *same* feeds that power the "Careers" page on the company's
own website, so they're stable, free, structured, and refreshed by the
company itself in real time -- the highest-confidence hiring signal you can
get without a paid data provider.

Update (verified live, 2026-07-26): this list was originally expanded from
public/training knowledge without a way to check it against the real APIs.
It's now been run for real -- 33 of the original 60 slugs are confirmed
live and pulled in 2294 real job postings on the first run. The other 27
came back 404 and have been removed below (see DEAD_SLUGS_CONFIRMED_404 for
exactly which ones, and why they're worth revisiting rather than silently
dropping forever). Companies switch ATS providers and rename boards over
time, so even this confirmed-good list can go stale -- if greenhouse_fetcher
logs a new failure, that's real signal, not a fluke.

To add a company yourself: open their public careers page, check the
Network tab for a request to one of the two URL patterns above, and copy
the slug out of it.
"""

GREENHOUSE_COMPANIES = [
    # AI / ML
    "anthropic",
    "scaleai",
    # dev tools / infra
    "gitlab",
    "elastic",
    "mongodb",
    "cloudflare",
    "webflow",
    "vercel",
    "circleci",
    "launchdarkly",
    "postman",
    # fintech
    "stripe",
    "affirm",
    "robinhood",
    "coinbase",
    "chime",
    "carta",
    # consumer / marketplace
    "airbnb",
    "instacart",
    "pinterest",
    "peloton",
    "duolingo",
    # productivity / SaaS
    "asana",
    "figma",
    "discord",
    "amplitude",
    "braze",
    "gusto",
    "smartsheet",
    "squarespace",
    # data / analytics
    "databricks",

    # --- Non-US employers, confirmed live 2026-07-29 via
    # `python -m ingestion.verify_slugs` (job counts as of that probe).
    # Before this the entire tracked list was American, so every non-US
    # event on the map was a US firm's overseas office.
    "coupang",  # Coupang (KR) -- 646 jobs at probe time
    "hellofresh",  # HelloFresh (DE) -- 347 jobs at probe time
    "wolt",  # Wolt (FI) -- 264 jobs at probe time
    "celonis",  # Celonis (DE) -- 237 jobs at probe time
    "adyen",  # Adyen (NL) -- 226 jobs at probe time
    "doctolib",  # Doctolib (FR) -- 161 jobs at probe time
    "intercom",  # Intercom (IE) -- 124 jobs at probe time
    "n26",  # N26 (DE) -- 72 jobs at probe time
    "monzo",  # Monzo (UK) -- 71 jobs at probe time
    "cabify",  # Cabify (ES) -- 63 jobs at probe time
    "getyourguide",  # GetYourGuide (DE) -- 55 jobs at probe time
    "truecaller",  # Truecaller (SE) -- 22 jobs at probe time
    "dataiku",  # Dataiku (FR) -- 21 jobs at probe time
    "veriff",  # Veriff (EE) -- 15 jobs at probe time
    "typeform",  # Typeform (ES) -- 11 jobs at probe time
    "trivago",  # Trivago (DE) -- 10 jobs at probe time
    "mercari",  # Mercari (JP) -- 3 jobs at probe time
]

LEVER_COMPANIES = [
    # "netflix" removed: confirmed 404 on Lever during the 2026-07-29 live
    # run. Either they moved off Lever or the slug changed. The fetcher
    # already skips a bad slug gracefully, but leaving it in means a failure
    # line in every single run, which is how real failures get tuned out.
    "palantir",

    # --- Non-US, confirmed live 2026-07-29 (see verify_slugs.py) ---
    "meesho",  # Meesho (IN) -- 48 jobs at probe time
    "cred",  # CRED (IN) -- 3 jobs at probe time
    "kavak",  # Kavak (MX) -- 3 jobs at probe time
]

# Confirmed 404 against the real Greenhouse/Lever APIs on 2026-07-26 -- not
# guesses anymore, actual HTTP responses. Likely explanations per company:
# they use a different ATS entirely (many switch to Ashby, Workday, or an
# in-house board), or the slug just isn't what was guessed here. Worth
# fixing individually (open the real careers page, check Network tab) if
# any of these matter to you -- not re-adding blind guesses.
#
# Greenhouse 404s: openai, cohere, huggingface, perplexityai, hashicorp,
#   confluent, retool, plaid, doordash, warbyparker, compass, etsy, notion,
#   docusign, segment, snowflakecomputing
# Lever 404s: shopify, brex, ramp, eventbrite, attentive, rippling, github,
#   sofi, grammarly, lyft, box

# The board *slug* ("snowflakecomputing", "scaleai") is what the ATS APIs
# need in the URL, but it's not a name a user should see on the map, and it
# doesn't match how the same company would appear from a WARN filing or a
# GDELT news headline (real name, e.g. "Snowflake", "Scale AI"). Every
# slug used above should have an entry here; greenhouse_fetcher.py falls
# back to `slug.title()` for anything missing (better than the bare slug,
# still worth adding a proper entry).
COMPANY_DISPLAY_NAMES = {
    "anthropic": "Anthropic", "scaleai": "Scale AI",
    "gitlab": "GitLab", "elastic": "Elastic",
    "mongodb": "MongoDB", "cloudflare": "Cloudflare",
    "webflow": "Webflow", "vercel": "Vercel",
    "circleci": "CircleCI", "launchdarkly": "LaunchDarkly", "postman": "Postman",
    "stripe": "Stripe", "affirm": "Affirm", "robinhood": "Robinhood",
    "coinbase": "Coinbase", "chime": "Chime", "carta": "Carta",
    "airbnb": "Airbnb", "instacart": "Instacart",
    "pinterest": "Pinterest", "peloton": "Peloton",
    "duolingo": "Duolingo",
    "asana": "Asana", "figma": "Figma", "discord": "Discord",
    "amplitude": "Amplitude", "braze": "Braze", "gusto": "Gusto",
    "smartsheet": "Smartsheet", "squarespace": "Squarespace",
    "databricks": "Databricks",
    "netflix": "Netflix", "palantir": "Palantir",
    # Non-US batch, confirmed 2026-07-29
    "coupang": "Coupang",
    "hellofresh": "HelloFresh",
    "wolt": "Wolt",
    "celonis": "Celonis",
    "adyen": "Adyen",
    "doctolib": "Doctolib",
    "intercom": "Intercom",
    "n26": "N26",
    "monzo": "Monzo",
    "cabify": "Cabify",
    "getyourguide": "GetYourGuide",
    "truecaller": "Truecaller",
    "dataiku": "Dataiku",
    "veriff": "Veriff",
    "typeform": "Typeform",
    "trivago": "Trivago",
    "mercari": "Mercari",
    "meesho": "Meesho",
    "cred": "CRED",
    "kavak": "Kavak",
    # Recovered via --sweep-dead, 2026-07-29
    "adjust": "Adjust",
    "airwallex": "Airwallex",
    "alan": "Alan",
    "brainly": "Brainly",
    "canva": "Canva",
    "deliveroo": "Deliveroo",
    "deliveryhero": "Delivery Hero",
    "docplanner": "Docplanner",
    "freshworks": "Freshworks",
    "improbable": "Improbable",
    "lemonade": "Lemonade",
    "miro": "Miro",
    "mollie": "Mollie",
    "personio": "Personio",
    "qonto": "Qonto",
    "satispay": "Satispay",
    "scalable": "Scalable Capital",
    "supercell": "Supercell",
    "swiggy": "Swiggy",
    "uipath": "UiPath",
    "wise": "Wise",
}

# Large, established employers that make layoff news but don't publish a
# clean public ATS feed for that (they're not hiring at volume, so there's
# no Greenhouse/Lever board to scrape for the *layoff* side of the story).
# Used by ingestion/gdelt_fetcher.py to keyword-match company mentions in
# news headlines. This is a much noisier signal than the ATS/WARN pipelines
# -- hence confidence="low" on everything gdelt_fetcher produces.
LAYOFF_WATCH_COMPANIES = [
    "Meta", "Amazon", "Google", "Microsoft", "Apple", "Intel", "Cisco",
    "Salesforce", "IBM", "Dell", "PayPal", "Spotify", "Tesla", "SAP",
    "Ericsson", "Nokia", "Unity", "Zillow", "Wayfair", "Booking.com",
    "Klarna", "Twitter", "X Corp", "HP", "VMware", "Qualcomm", "eBay",
    "Snap", "Twilio", "Roku", "Yahoo", "Indeed", "Zoom", "DocuSign",
    "Riot Games", "Electronic Arts", "Activision Blizzard", "Philips",
    "Siemens", "Bosch", "SAP SE", "Infosys", "Wipro", "TCS", "Accenture",
]

# Career page URLs to scan for schema.org/JobPosting structured data (see
# ingestion/jobposting_fetcher.py). Unlike the Greenhouse/Lever slug lists
# above, this started deliberately EMPTY rather than pre-filled with more
# guesses -- the 27-of-60 dead-slug lesson from those lists (see the note
# at the top of this file) is that unverified guesses about a third
# party's technical setup are wrong often enough to not be worth adding
# blind. Use jobposting_discovery.py (crawls a domain's sitemap) or
# check_jobposting_markup.py (checks one URL) to confirm a URL actually
# carries the markup before adding it here.
#
# Confirmed live (2026-07-27) via `python -m ingestion.jobposting_discovery
# https://careers.cisco.com` -- Cisco is not on Greenhouse/Lever, so this is
# real net-new hiring coverage for a company we previously only had
# layoff-side signal for (via LAYOFF_WATCH_COMPANIES/gdelt_fetcher). These
# happen to be Canada/French-locale postings -- an artifact of where the
# 50-URL discovery cap landed in Cisco's sitemap, not a deliberate filter;
# re-running discovery (or raising jobposting_discovery.MAX_CANDIDATES_PER_DOMAIN)
# would likely turn up postings from other locales/countries too.
JOBPOSTING_SEED_URLS = [
    "https://careers.cisco.com/ca/fr/job/CISCISGLOBAL1448583EXTERNALFRCA/【障碍者採用枠】HR-Operations-Support",
    "https://careers.cisco.com/ca/fr/job/CISCISGLOBAL2001350EXTERNALFRCA/Spécialiste-en-ingénierie-des-solutions",
    "https://careers.cisco.com/ca/fr/job/CISCISGLOBAL2012855EXTERNALFRCA/Splunk-Solutions-Engineer-Intern",
    "https://careers.cisco.com/ca/fr/job/CISCISGLOBAL2012725EXTERNALFRCA/Virtual-Sales-Account-Executive-Splunk",
    "https://careers.cisco.com/ca/fr/job/CISCISGLOBAL2003969EXTERNALFRCA/Observability-Solutions-Architect",
    "https://careers.cisco.com/ca/fr/job/CISCISGLOBAL1446104EXTERNALFRCA/Strategic-Account-Executive-大手既存グループ企業担当-Splunk",
    "https://careers.cisco.com/ca/fr/job/CISCISGLOBAL2019307EXTERNALFRCA/Directeur-de-compte-Architecture",
    "https://careers.cisco.com/ca/fr/job/CISCISGLOBAL2000962EXTERNALFRCA/Solutions-Engineer-Network-Data-center-Cisco",
    "https://careers.cisco.com/ca/fr/job/CISCISGLOBAL2015544EXTERNALFRCA/Account-Executive-Splunk-New-England",
    "https://careers.cisco.com/ca/fr/job/CISCISGLOBAL2018911EXTERNALFRCA/Solutions-Engineer-ThousandEyes-Assurance-AI-Enterprise",
    "https://careers.cisco.com/ca/fr/job/CISCISGLOBAL2018653EXTERNALFRCA/Associate-Sales-Representative-Japan-Cisco-Sales-Associates-Program",

    # Re-ran discovery (2026-07-27) after fixing the per-sitemap clumping
    # bug -- this batch spans two locales (ca/fr and global/en) instead of
    # just one, confirming the fix. All 23 are net-new job IDs, no overlap
    # with the batch above.
    "https://careers.cisco.com/ca/fr/job/CISCISGLOBAL2017935EXTERNALFRCA/ASIC-DFT-Technical-Leader-CDC",
    "https://careers.cisco.com/ca/fr/job/CISCISGLOBAL2009057EXTERNALFRCA/HW-Engineer",
    "https://careers.cisco.com/ca/fr/job/CISCISGLOBAL2018665EXTERNALFRCA/Chef-de-la-consultation-avec-les-personnes",
    "https://careers.cisco.com/ca/fr/job/CISCISGLOBAL2016864EXTERNALFRCA/Software-Consulting-Engineer",
    "https://careers.cisco.com/ca/fr/job/CISCISGLOBAL2015659EXTERNALFRCA/Directeur-de-l-expérience-client",
    "https://careers.cisco.com/ca/fr/job/CISCISGLOBAL2019405EXTERNALFRCA/DFT-DV-Engineer-7-years-DFT-DV-UVM-System-Verilog",
    "https://careers.cisco.com/ca/fr/job/CISCISGLOBAL2011968EXTERNALFRCA/SDWAN-L3-Test-Engineering-Technical-Leader-L2-L3-security-Network-automation-IPSEC-and-cloud-security-11-15-Years",
    "https://careers.cisco.com/ca/fr/job/CISCISGLOBAL2015242EXTERNALFRCA/Senior-Splunk-Technical-Account-Manager-Cybersecurity",
    "https://careers.cisco.com/ca/fr/job/CISCISGLOBAL2015644EXTERNALFRCA/Consulting-Engineer",
    "https://careers.cisco.com/ca/fr/job/CISCISGLOBAL2019592EXTERNALFRCA/Hardware-Engineering-Program-Project-Manager-10-to-15-Years-Bangalore",
    "https://careers.cisco.com/global/en/job/CISCISGLOBAL2012337EXTERNALENGLOBAL/Mixed-Signal-Design-Developer",
    "https://careers.cisco.com/global/en/job/CISCISGLOBAL2011929EXTERNALENGLOBAL/SDWAN-Platform-Test-Engineer-L2-L3-Protocols-Routing-Python-Automation-8-12-yrs",
    "https://careers.cisco.com/global/en/job/CISCISGLOBAL2012567EXTERNALENGLOBAL/Mechanical-Engineering-Technical-Leader",
    "https://careers.cisco.com/global/en/job/CISCISGLOBAL2014738EXTERNALENGLOBAL/Consulting-Engineer-Data-Center",
    "https://careers.cisco.com/global/en/job/CISCISGLOBAL2015103EXTERNALENGLOBAL/Software-Engineering-Technical-Leader",
    "https://careers.cisco.com/global/en/job/CISCISGLOBAL2013054EXTERNALENGLOBAL/Senior-Kubernetes-Platform-Engineer-AI-ML-Infrastructure",
    "https://careers.cisco.com/global/en/job/CISCISGLOBAL2015030EXTERNALENGLOBAL/Implementation-Engineer-ThousandEyes",
    "https://careers.cisco.com/global/en/job/CISCISGLOBAL2014639EXTERNALENGLOBAL/Software-Engineer",
    "https://careers.cisco.com/global/en/job/CISCISGLOBAL2014972EXTERNALENGLOBAL/Software-Engineering-Technical-Leader",
    "https://careers.cisco.com/global/en/job/CISCISGLOBAL2015361EXTERNALENGLOBAL/Customer-Experience-Customer-Success-Specialist-CAI",
    "https://careers.cisco.com/global/en/job/CISCISGLOBAL2018231EXTERNALENGLOBAL/Software-Engineer-Front-End",
    "https://careers.cisco.com/global/en/job/CISCISGLOBAL2017490EXTERNALENGLOBAL/Quality-Engineer",
    "https://careers.cisco.com/global/en/job/CISCISGLOBAL2016450EXTERNALENGLOBAL/Hardware-Validation-Engineer-High-Speed-Interfaces-Optics-SERDES-Signal-Integrity-Automation-AI-4-to-8-Years",

    # Accenture -- confirmed live (2026-07-27) via jobposting_discovery.py.
    # Also not on Greenhouse/Lever, also previously layoff-signal-only.
    # All 7 landed on the au-en (Australia) locale in this run -- same
    # kind of locale clustering as Cisco's first run, just not fully
    # eliminated by the per-sitemap cap when a domain only has a couple of
    # locale sitemaps total. Re-running discovery periodically should pick
    # up other locales as their sitemaps get crawled in a different order.
    "https://www.accenture.com/au-en/careers/jobdetails?id=R00324810_en",
    "https://www.accenture.com/au-en/careers/jobdetails?id=R00315631_en",
    "https://www.accenture.com/au-en/careers/jobdetails?id=R00325555_en",
    "https://www.accenture.com/au-en/careers/jobdetails?id=14379029_en",
    "https://www.accenture.com/au-en/careers/jobdetails?id=14504547_en",
    "https://www.accenture.com/au-en/careers/jobdetails?id=14454294_en",
    "https://www.accenture.com/au-en/careers/jobdetails?id=14265823_en",
]


# ---------------------------------------------------------------------------
# Additional public ATS boards (see ingestion/ats_fetcher.py)
# ---------------------------------------------------------------------------
# Greenhouse/Lever skew hard toward US tech startups. These vendors are where
# a lot of European and mid-market hiring actually lives, so they're the
# cheapest route to coverage that isn't just "more San Francisco".
#
# These lists are slugs only -- the part in the board URL. They start SMALL
# and unverified rather than large and guessed, for the same reason
# JOBPOSTING_SEED_URLS started empty: a wrong slug 404s indistinguishably
# from a company that simply doesn't use that vendor, so a long guessed list
# creates noise that looks like data. Confirm a slug in a browser
# (e.g. https://jobs.ashbyhq.com/<slug>) before adding it.

ASHBY_COMPANIES = [
    # e.g. "ramp", "linear", "vanta" -- confirm at jobs.ashbyhq.com/<slug>

    # Recovered 2026-07-29 by `verify_slugs.py --sweep-dead`: these had
    # 404'd on Greenhouse/Lever, which only ever meant "not on those two".
    "airwallex",  # Airwallex (AU) -- 614 jobs at probe time
    "deliveroo",  # Deliveroo (UK) -- 186 jobs at probe time
    "uipath",  # UiPath (RO) -- 116 jobs at probe time
    "alan",  # Alan (FR) -- 95 jobs at probe time
    "satispay",  # Satispay (IT) -- 86 jobs at probe time
    "miro",  # Miro (NL) -- 40 jobs at probe time
    "qonto",  # Qonto (FR) -- 40 jobs at probe time
    "supercell",  # Supercell (FI) -- 38 jobs at probe time
    "mollie",  # Mollie (NL) -- 37 jobs at probe time
    "lemonade",  # Lemonade (IL) -- 30 jobs at probe time
    "docplanner",  # Docplanner (PL) -- 26 jobs at probe time
    "improbable",  # Improbable (UK) -- 9 jobs at probe time
    "brainly",  # Brainly (PL) -- 1 jobs at probe time
]

SMARTRECRUITERS_COMPANIES = [
    # e.g. "Visa", "Bosch" -- confirm at jobs.smartrecruiters.com/<slug>

    # Recovered 2026-07-29 by `verify_slugs.py --sweep-dead`: these had
    # 404'd on Greenhouse/Lever, which only ever meant "not on those two".
    "deliveryhero",  # Delivery Hero (DE) -- 1075 jobs at probe time
    "wise",  # Wise (UK) -- 400 jobs at probe time
    "canva",  # Canva (AU) -- 236 jobs at probe time
    "freshworks",  # Freshworks (IN) -- 143 jobs at probe time
    "swiggy",  # Swiggy (IN) -- 7 jobs at probe time
]

RECRUITEE_COMPANIES = [
    # confirm at https://<slug>.recruitee.com/

    # Recovered 2026-07-29 by `verify_slugs.py --sweep-dead`: these had
    # 404'd on Greenhouse/Lever, which only ever meant "not on those two".
    "adjust",  # Adjust (DE) -- 29 jobs at probe time
    "personio",  # Personio (DE) -- 1 jobs at probe time
]

WORKABLE_COMPANIES = [
    # confirm at https://apply.workable.com/<slug>/

    # Recovered 2026-07-29 by `verify_slugs.py --sweep-dead`: these had
    # 404'd on Greenhouse/Lever, which only ever meant "not on those two".
    "scalable",  # Scalable Capital (DE) -- 5 jobs at probe time
]


# ---------------------------------------------------------------------------
# Workday career sites (see ingestion/workday_fetcher.py)
# ---------------------------------------------------------------------------
# Workday is the biggest single coverage unlock here -- it's what most large,
# established employers run, which is exactly the segment Greenhouse/Lever
# miss entirely.
#
# Each entry needs three parts, because a Workday URL has three variable
# pieces and none of them is derivable from the company name:
#
#   {"tenant": "nvidia", "site": "NVIDIAExternalCareerSite",
#    "host": "wd5.myworkdayjobs.com"}
#
# The `wd1/wd3/wd5...` number is assigned per customer. Don't guess it --
# run the discovery helper, which probes the candidates and prints what
# actually answers:
#
#   python -m ingestion.workday_fetcher --discover <tenant> [site]
#
# Empty on purpose until entries are confirmed live: an unverified board is
# indistinguishable from a broken one.
WORKDAY_BOARDS = [
]


# ---------------------------------------------------------------------------
# Candidate non-US employers (see ingestion/verify_slugs.py)
# ---------------------------------------------------------------------------
# Why this exists: as of 2026-07-29 the tracked list was 67 companies and
# every one of them was American. 25% of events were non-US, but *all* of
# those were foreign offices of US firms -- Databricks in Amsterdam, Stripe
# in Dublin. There was not a single European, Asian or Latin American
# employer in the dataset. Expanding the city table barely moves that,
# because nobody in the list is posting jobs in Warsaw or São Paulo.
#
# These are CANDIDATES, kept strictly apart from the verified lists above.
# They're informed guesses at each company's board slug, not confirmed
# facts: a wrong slug 404s indistinguishably from a company that doesn't use
# that vendor. The fetchers already skip a bad slug gracefully, but an
# unverified guess must never sit in a list the project treats as known-good.
#
# Confirm them in one pass, then move the winners into the real lists:
#
#     python -m ingestion.verify_slugs
#
# Format: (vendor, slug, human name, region)
CANDIDATE_BOARDS = [
    # Resolved 2026-07-29: 20 of the original 79 were live and have been
    # promoted into GREENHOUSE_COMPANIES / LEVER_COMPANIES above. The rest
    # are recorded in CANDIDATE_SLUGS_CONFIRMED_404 rather than left here,
    # so they aren't re-probed on every sweep.
    #
    # Board exists but returned zero postings. Not a wrong slug and not
    # worth promoting either -- it would contribute nothing today, but may
    # start posting later, so it stays a candidate rather than being
    # recorded as dead.
    ("greenhouse", "nubank", "Nubank", "BR"),
]

# Confirmed 404 on 2026-07-29 via verify_slugs.py -- actual HTTP responses,
# not guesses. Kept so the same names aren't guessed again next time
# somebody notices coverage is thin in these regions.
#
# Worth understanding rather than writing off: a 404 here almost always
# means the company uses an ATS this project doesn't read yet (Workday,
# SmartRecruiters, Ashby, Teamtailor, SuccessFactors) or runs its own board.
# Several of these are exactly the large European employers that would move
# the map most -- Zalando, Klarna, Spotify, Delivery Hero, UiPath, Bolt.
# Finding their real board is a per-company job: open the careers page,
# watch the Network tab, and add it to the right vendor list.
CANDIDATE_SLUGS_CONFIRMED_404 = {
    "UK": ["revolut", "starlingbank", "checkout", "darktrace"],
    "IE": ["workhuman"],
    "DE": ["zalando"],
    "NL": ["backbase"],
    "SE": ["klarna", "spotify"],
    "DK": ["unity"],
    "FR": ["contentsquare"],
    "ES": ["glovo", "factorial"],
    "LT": ["vinted", "nordsecurity"],
    "EE": ["pipedrive", "bolt"],
    "PL": ["booksy"],
    "CZ": ["productboard"],
    "IN": ["razorpay", "zomato", "browserstack", "phonepe", "zoho"],
    "AU": ["safetyculture"],
    "SG": ["grabtaxi", "seagroup", "ninjavan"],
    "JP": ["rakuten"],
    "ID": ["gojek"],
    "CO": ["rappi"],
    "AR": ["mercadolibre"],
    "UY": ["dlocal"],
    "IL": ["wix", "monday"],
    "NG": ["flutterwave", "paystack"],
}