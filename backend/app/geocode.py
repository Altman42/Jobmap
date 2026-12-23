"""
MVP geocoding: a static lookup table of major tech hubs worldwide.

Why static instead of a geocoding API: every real geocoding API worth using
(Google, Mapbox, HERE) is paid past a small free quota, and free options like
Nominatim have a strict 1 req/sec rate limit and ask you not to hammer them
for bulk/production use. Job listings and layoff filings cluster heavily in a
few hundred metro areas worldwide, so a static table gets you most of the way
for literally free. Anything that doesn't match is dropped rather than mis-
placed on the map -- silently wrong points are worse than missing ones for a
product whose whole pitch is "trustworthy signal."

Scope: started US-only, now includes the major non-US tech hubs too, since
the long-term product vision is a genuine world map. Coverage is deliberately
uneven -- it follows where tech hiring/layoffs actually concentrate, not
population.
"""
import re
import unicodedata

# lowercase city (and common aliases) -> (lat, lon, region, country)
TECH_HUBS = {
    # --- US: West ---
    "san francisco": (37.7749, -122.4194, "CA", "US"),
    "sf": (37.7749, -122.4194, "CA", "US"),
    "san jose": (37.3382, -121.8863, "CA", "US"),
    "sunnyvale": (37.3688, -122.0363, "CA", "US"),
    "mountain view": (37.3861, -122.0839, "CA", "US"),
    "palo alto": (37.4419, -122.1430, "CA", "US"),
    "menlo park": (37.4530, -122.1817, "CA", "US"),
    "santa clara": (37.3541, -121.9552, "CA", "US"),
    "oakland": (37.8044, -122.2712, "CA", "US"),
    "los angeles": (34.0522, -118.2437, "CA", "US"),
    "san diego": (32.7157, -117.1611, "CA", "US"),
    "seattle": (47.6062, -122.3321, "WA", "US"),
    "bellevue": (47.6101, -122.2015, "WA", "US"),
    "redmond": (47.6740, -122.1215, "WA", "US"),
    "portland": (45.5152, -122.6784, "OR", "US"),
    "phoenix": (33.4484, -112.0740, "AZ", "US"),
    "tempe": (33.4255, -111.9400, "AZ", "US"),
    "salt lake city": (40.7608, -111.8910, "UT", "US"),
    "provo": (40.2338, -111.6585, "UT", "US"),
    "denver": (39.7392, -104.9903, "CO", "US"),
    "boulder": (40.0150, -105.2705, "CO", "US"),
    "las vegas": (36.1699, -115.1398, "NV", "US"),

    # --- US: Central / South ---
    "austin": (30.2672, -97.7431, "TX", "US"),
    "dallas": (32.7767, -96.7970, "TX", "US"),
    "houston": (29.7604, -95.3698, "TX", "US"),
    "san antonio": (29.4241, -98.4936, "TX", "US"),
    "chicago": (41.8781, -87.6298, "IL", "US"),
    "minneapolis": (44.9778, -93.2650, "MN", "US"),
    "detroit": (42.3314, -83.0458, "MI", "US"),
    "columbus": (39.9612, -82.9988, "OH", "US"),
    "cincinnati": (39.1031, -84.5120, "OH", "US"),
    "indianapolis": (39.7684, -86.1581, "IN", "US"),
    "nashville": (36.1627, -86.7816, "TN", "US"),
    "atlanta": (33.7490, -84.3880, "GA", "US"),
    "miami": (25.7617, -80.1918, "FL", "US"),

    # --- US: East ---
    "new york": (40.7128, -74.0060, "NY", "US"),
    "new york city": (40.7128, -74.0060, "NY", "US"),
    "nyc": (40.7128, -74.0060, "NY", "US"),
    "brooklyn": (40.6782, -73.9442, "NY", "US"),
    "boston": (42.3601, -71.0589, "MA", "US"),
    "cambridge": (42.3736, -71.1097, "MA", "US"),
    "philadelphia": (39.9526, -75.1652, "PA", "US"),
    "pittsburgh": (40.4406, -79.9959, "PA", "US"),
    "washington": (38.9072, -77.0369, "DC", "US"),
    "washington dc": (38.9072, -77.0369, "DC", "US"),
    "arlington": (38.8816, -77.0910, "VA", "US"),
    "reston": (38.9586, -77.3570, "VA", "US"),
    "raleigh": (35.7796, -78.6382, "NC", "US"),
    "durham": (35.9940, -78.8986, "NC", "US"),
    "charlotte": (35.2271, -80.8431, "NC", "US"),
    "remote": (39.8283, -98.5795, None, "US"),  # geographic center of contiguous US, low precision

    # --- Canada ---
    "toronto": (43.6532, -79.3832, "ON", "CA"),
    "vancouver": (49.2827, -123.1207, "BC", "CA"),
    "montreal": (45.5019, -73.5674, "QC", "CA"),
    "ottawa": (45.4215, -75.6972, "ON", "CA"),
    "waterloo": (43.4643, -80.5204, "ON", "CA"),

    # --- UK / Ireland ---
    "london": (51.5074, -0.1278, None, "GB"),
    "manchester": (53.4808, -2.2426, None, "GB"),
    "dublin": (53.3498, -6.2603, None, "IE"),

    # --- Western Europe ---
    "berlin": (52.5200, 13.4050, None, "DE"),
    "munich": (48.1351, 11.5820, None, "DE"),
    "amsterdam": (52.3676, 4.9041, None, "NL"),
    "paris": (48.8566, 2.3522, None, "FR"),
    "zurich": (47.3769, 8.5417, None, "CH"),
    "stockholm": (59.3293, 18.0686, None, "SE"),
    "lisbon": (38.7223, -9.1393, None, "PT"),
    "barcelona": (41.3851, 2.1734, None, "ES"),
    "madrid": (40.4168, -3.7038, None, "ES"),

    # --- Eastern Europe ---
    "warsaw": (52.2297, 21.0122, None, "PL"),
    "krakow": (50.0647, 19.9450, None, "PL"),
    "prague": (50.0755, 14.4378, None, "CZ"),

    # --- Middle East ---
    "tel aviv": (32.0853, 34.7818, None, "IL"),

    # --- India ---
    "bangalore": (12.9716, 77.5946, None, "IN"),
    "bengaluru": (12.9716, 77.5946, None, "IN"),
    "hyderabad": (17.3850, 78.4867, None, "IN"),
    "pune": (18.5204, 73.8567, None, "IN"),
    "gurugram": (28.4595, 77.0266, None, "IN"),
    "gurgaon": (28.4595, 77.0266, None, "IN"),

    # --- APAC ---
    "singapore": (1.3521, 103.8198, None, "SG"),
    "tokyo": (35.6762, 139.6503, None, "JP"),
    "sydney": (-33.8688, 151.2093, None, "AU"),
    "melbourne": (-37.8136, 144.9631, None, "AU"),

    # -----------------------------------------------------------------
    # Added from the first geocode-loss report on live data (2026-07-29).
    # Accent folding fixed the spellings that only *looked* missing
    # (Kraków, Zürich); these are genuinely absent places that were
    # showing up in the dropped list, plus local-language names, which is
    # how boards in those countries actually write them.
    # -----------------------------------------------------------------
    # Germany / DACH -- "münchen" is not an accent variant of "munich",
    # it's a different word, so it needs its own key.
    "munchen": (48.1351, 11.5820, None, "DE"),
    "hamburg": (53.5511, 9.9937, None, "DE"),
    "frankfurt": (50.1109, 8.6821, None, "DE"),
    "cologne": (50.9375, 6.9603, None, "DE"),
    "koln": (50.9375, 6.9603, None, "DE"),
    "dusseldorf": (51.2277, 6.7735, None, "DE"),
    "stuttgart": (48.7758, 9.1829, None, "DE"),
    "vienna": (48.2082, 16.3738, None, "AT"),
    "wien": (48.2082, 16.3738, None, "AT"),
    "geneva": (46.2044, 6.1432, None, "CH"),

    # Eastern / Central Europe
    "wroclaw": (51.1079, 17.0385, None, "PL"),
    "gdansk": (54.3520, 18.6466, None, "PL"),
    "poznan": (52.4064, 16.9252, None, "PL"),
    "belgrade": (44.7866, 20.4489, None, "RS"),
    "sofia": (42.6977, 23.3219, None, "BG"),
    "bucharest": (44.4268, 26.1025, None, "RO"),
    "cluj": (46.7712, 23.6236, None, "RO"),
    "zagreb": (45.8150, 15.9819, None, "HR"),
    "budapest": (47.4979, 19.0402, None, "HU"),
    "tallinn": (59.4370, 24.7536, None, "EE"),
    "vilnius": (54.6872, 25.2797, None, "LT"),
    "riga": (56.9496, 24.1052, None, "LV"),
    "brno": (49.1951, 16.6068, None, "CZ"),

    # Southern / Western Europe
    "porto": (41.1579, -8.6291, None, "PT"),
    "valencia": (39.4699, -0.3763, None, "ES"),
    "milan": (45.4642, 9.1900, None, "IT"),
    "rome": (41.9028, 12.4964, None, "IT"),
    "copenhagen": (55.6761, 12.5683, None, "DK"),
    "oslo": (59.9139, 10.7522, None, "NO"),
    "helsinki": (60.1699, 24.9384, None, "FI"),
    "gothenburg": (57.7089, 11.9746, None, "SE"),
    "malmo": (55.6050, 13.0038, None, "SE"),
    "brussels": (50.8503, 4.3517, None, "BE"),
    "ghent": (51.0543, 3.7174, None, "BE"),

    # UK / Ireland beyond London
    "edinburgh": (55.9533, -3.1883, None, "GB"),
    "glasgow": (55.8642, -4.2518, None, "GB"),
    "belfast": (54.5973, -5.9301, None, "GB"),
    "leeds": (53.8008, -1.5491, None, "GB"),
    "bristol": (51.4545, -2.5879, None, "GB"),
    "cork": (51.8985, -8.4756, None, "IE"),

    # Latin America
    "sao paulo": (-23.5505, -46.6333, None, "BR"),
    "rio de janeiro": (-22.9068, -43.1729, None, "BR"),
    "buenos aires": (-34.6037, -58.3816, None, "AR"),
    "mexico city": (19.4326, -99.1332, None, "MX"),
    "guadalajara": (20.6597, -103.3496, None, "MX"),
    "bogota": (4.7110, -74.0721, None, "CO"),
    "santiago": (-33.4489, -70.6693, None, "CL"),
    "montevideo": (-34.9011, -56.1645, None, "UY"),

    # APAC / other
    "seoul": (37.5665, 126.9780, None, "KR"),
    "taipei": (25.0330, 121.5654, None, "TW"),
    "shanghai": (31.2304, 121.4737, None, "CN"),
    "beijing": (39.9042, 116.4074, None, "CN"),
    "hong kong": (22.3193, 114.1694, None, "HK"),
    "auckland": (-36.8485, 174.7633, None, "NZ"),
    "brisbane": (-27.4698, 153.0251, None, "AU"),
    "perth": (-31.9505, 115.8605, None, "AU"),
    "manila": (14.5995, 120.9842, None, "PH"),
    "jakarta": (-6.2088, 106.8456, None, "ID"),
    "kuala lumpur": (3.1390, 101.6869, None, "MY"),
    "ho chi minh": (10.8231, 106.6297, None, "VN"),
    "chennai": (13.0827, 80.2707, None, "IN"),
    "mumbai": (19.0760, 72.8777, None, "IN"),
    "delhi": (28.7041, 77.1025, None, "IN"),
    "noida": (28.5355, 77.3910, None, "IN"),
    "cairo": (30.0444, 31.2357, None, "EG"),
    "nairobi": (-1.2921, 36.8219, None, "KE"),
    "cape town": (-33.9249, 18.4241, None, "ZA"),
    "johannesburg": (-26.2041, 28.0473, None, "ZA"),
    "dubai": (25.2048, 55.2708, None, "AE"),
    "istanbul": (41.0082, 28.9784, None, "TR"),

    # Central Asia and the Caucasus.
    "almaty": (43.2380, 76.8829, None, "KZ"),
    "astana": (51.1694, 71.4491, None, "KZ"),
    "shymkent": (42.3417, 69.5901, None, "KZ"),
    "tashkent": (41.2995, 69.2401, None, "UZ"),
    "bishkek": (42.8746, 74.5698, None, "KG"),
    "tbilisi": (41.7151, 44.8271, None, "GE"),
    "yerevan": (40.1792, 44.4991, None, "AM"),
    "baku": (40.4093, 49.8671, None, "AZ"),

    # -----------------------------------------------------------------
    # Second geocode-loss report (2026-07-29), after the non-US employer
    # batch went in. These are the places those companies actually post in,
    # which the first pass couldn't have revealed -- there was nobody
    # hiring there yet.
    # -----------------------------------------------------------------
    # Local-language spellings. "warszawa" was hiding as country-only
    # ("...Poland" matched) while carrying 20 real postings.
    "warszawa": (52.2297, 21.0122, None, "PL"),
    "wien": (48.2082, 16.3738, None, "AT"),
    "praha": (50.0755, 14.4378, None, "CZ"),
    "lisboa": (38.7223, -9.1393, None, "PT"),
    "roma": (41.9028, 12.4964, None, "IT"),
    "milano": (45.4642, 9.1900, None, "IT"),
    "muenchen": (48.1351, 11.5820, None, "DE"),
    "goteborg": (57.7089, 11.9746, None, "SE"),
    "kobenhavn": (55.6761, 12.5683, None, "DK"),

    "doha": (25.2854, 51.5310, None, "QA"),
    "taichung": (24.1477, 120.6736, None, "TW"),
    "kaohsiung": (22.6273, 120.3014, None, "TW"),
    "reykjavik": (64.1466, -21.9426, None, "IS"),
    "aarhus": (56.1629, 10.2039, None, "DK"),
    "nantes": (47.2184, -1.5536, None, "FR"),
    "lyon": (45.7640, 4.8357, None, "FR"),
    "toulouse": (43.6047, 1.4442, None, "FR"),
    "bordeaux": (44.8378, -0.5792, None, "FR"),
    "lille": (50.6292, 3.0573, None, "FR"),
    "marseille": (43.2965, 5.3698, None, "FR"),
    "seville": (37.3891, -5.9845, None, "ES"),
    "bilbao": (43.2630, -2.9350, None, "ES"),
    "malaga": (36.7213, -4.4214, None, "ES"),
    "turin": (45.0703, 7.6869, None, "IT"),
    "bologna": (44.4949, 11.3426, None, "IT"),
    "leipzig": (51.3397, 12.3731, None, "DE"),
    "dresden": (51.0504, 13.7373, None, "DE"),
    "nuremberg": (49.4521, 11.0767, None, "DE"),
    "hannover": (52.3759, 9.7320, None, "DE"),
    "rotterdam": (51.9244, 4.4777, None, "NL"),
    "utrecht": (52.0907, 5.1214, None, "NL"),
    "eindhoven": (51.4416, 5.4697, None, "NL"),
    "antwerp": (51.2194, 4.4025, None, "BE"),
    "zaragoza": (41.6488, -0.8891, None, "ES"),
    "bratislava": (48.1486, 17.1077, None, "SK"),
    "ljubljana": (46.0569, 14.5058, None, "SI"),
    "athens": (37.9838, 23.7275, None, "GR"),
    "thessaloniki": (40.6401, 22.9444, None, "GR"),
    "seoul": (37.5665, 126.9780, None, "KR"),
    "busan": (35.1796, 129.0756, None, "KR"),
    "osaka": (34.6937, 135.5023, None, "JP"),
    "fukuoka": (33.5904, 130.4017, None, "JP"),
    "ahmedabad": (23.0225, 72.5714, None, "IN"),
    "kolkata": (22.5726, 88.3639, None, "IN"),
    "jaipur": (26.9124, 75.7873, None, "IN"),
    "kochi": (9.9312, 76.2673, None, "IN"),
    "coimbatore": (11.0168, 76.9558, None, "IN"),

    # Fourth loss report (2026-07-29). Mostly second-tier European cities
    # and APAC/Gulf metros the new employers actually post in.
    "munster": (51.9607, 7.6261, None, "DE"),
    "essen": (51.4556, 7.0116, None, "DE"),
    "dortmund": (51.5136, 7.4653, None, "DE"),
    "bremen": (53.0793, 8.8017, None, "DE"),
    "karlsruhe": (49.0069, 8.4037, None, "DE"),
    "mannheim": (49.4875, 8.4660, None, "DE"),
    "naples": (40.8518, 14.2681, None, "IT"),
    "florence": (43.7696, 11.2558, None, "IT"),
    "luxembourg": (49.6116, 6.1319, None, "LU"),
    "muscat": (23.5880, 58.3829, None, "OM"),
    "taguig": (14.5176, 121.0509, None, "PH"),
    "makati": (14.5547, 121.0244, None, "PH"),
    "caba": (-34.6037, -58.3816, None, "AR"),   # Ciudad Autónoma de Buenos Aires
    "kuwait": (29.3759, 47.9774, None, "KW"),
    "doha qatar": (25.2854, 51.5310, None, "QA"),
    "irakleio": (35.3387, 25.1442, None, "GR"),
    "heraklion": (35.3387, 25.1442, None, "GR"),
    "patras": (38.2466, 21.7346, None, "GR"),
    "graz": (47.0707, 15.4395, None, "AT"),
    "linz": (48.3069, 14.2858, None, "AT"),
    "basel": (47.5596, 7.5886, None, "CH"),
    "bern": (46.9480, 7.4474, None, "CH"),
    "lausanne": (46.5197, 6.6323, None, "CH"),
    "strasbourg": (48.5734, 7.7521, None, "FR"),
    "rennes": (48.1173, -1.6778, None, "FR"),
    "montpellier": (43.6108, 3.8767, None, "FR"),
    "grenoble": (45.1885, 5.7245, None, "FR"),
    "sophia antipolis": (43.6167, 7.0500, None, "FR"),
    "cardiff": (51.4816, -3.1791, None, "GB"),
    "newcastle": (54.9783, -1.6178, None, "GB"),
    "sheffield": (53.3811, -1.4701, None, "GB"),
    "nottingham": (52.9548, -1.1581, None, "GB"),
    "oxford": (51.7520, -1.2577, None, "GB"),
    "brighton": (50.8225, -0.1372, None, "GB"),
    "galway": (53.2707, -9.0568, None, "IE"),
    "limerick": (52.6638, -8.6267, None, "IE"),
    "malmo": (55.6050, 13.0038, None, "SE"),
    "uppsala": (59.8586, 17.6389, None, "SE"),
    "trondheim": (63.4305, 10.3951, None, "NO"),
    "bergen": (60.3913, 5.3221, None, "NO"),
    "tampere": (61.4978, 23.7610, None, "FI"),
    "espoo": (60.2055, 24.6559, None, "FI"),
    "odense": (55.4038, 10.4024, None, "DK"),
    "groningen": (53.2194, 6.5665, None, "NL"),
    "the hague": (52.0705, 4.3007, None, "NL"),
    "leuven": (50.8798, 4.7005, None, "BE"),
    "katowice": (50.2649, 19.0238, None, "PL"),
    "lodz": (51.7592, 19.4560, None, "PL"),
    "szczecin": (53.4285, 14.5528, None, "PL"),
    "ostrava": (49.8209, 18.2625, None, "CZ"),
    "kosice": (48.7164, 21.2611, None, "SK"),
    "timisoara": (45.7489, 21.2087, None, "RO"),
    "iasi": (47.1585, 27.6014, None, "RO"),
    "novi sad": (45.2671, 19.8335, None, "RS"),
    "plovdiv": (42.1354, 24.7453, None, "BG"),
    "izmir": (38.4237, 27.1428, None, "TR"),
    "ankara": (39.9334, 32.8597, None, "TR"),

    # Third loss report (2026-07-29), after the ATS-board batch went live.
    "calgary": (51.0447, -114.0719, "AB", "CA"),
    "edmonton": (53.5461, -113.4938, "AB", "CA"),
    "winnipeg": (49.8951, -97.1384, "MB", "CA"),
    "halifax": (44.6488, -63.5752, "NS", "CA"),
    "victoria": (48.4284, -123.3656, "BC", "CA"),
    "kitchener": (43.4516, -80.4925, "ON", "CA"),
    "mississauga": (43.5890, -79.6441, "ON", "CA"),
    "aveiro": (40.6405, -8.6538, None, "PT"),
    "braga": (41.5454, -8.4265, None, "PT"),
    "coimbra": (40.2033, -8.4103, None, "PT"),
    "amstelveen": (52.3114, 4.8701, None, "NL"),
    "plano": (33.0198, -96.6989, "TX", "US"),
    "goodyear": (33.4353, -112.3576, "AZ", "US"),
    "san jose costa rica alias": (9.9281, -84.0907, None, "CR"),
    "san mateo": (37.5630, -122.3255, "CA", "US"),
    "redwood city": (37.4852, -122.2364, "CA", "US"),
    "adelaide": (-34.9285, 138.6007, None, "AU"),
    "derby": (52.9225, -1.4746, None, "GB"),
    "honolulu": (21.3069, -157.8583, "HI", "US"),
    "sao jose dos campos": (-23.2237, -45.9009, None, "BR"),
    "verden": (52.9226, 9.2311, None, "DE"),
    "canberra": (-35.2809, 149.1300, None, "AU"),
    "wellington": (-41.2865, 174.7762, None, "NZ"),
    "christchurch": (-43.5321, 172.6362, None, "NZ"),
    "cebu": (10.3157, 123.8854, None, "PH"),
    "hanoi": (21.0278, 105.8342, None, "VN"),
    "bangkok": (13.7563, 100.5018, None, "TH"),
    "karachi": (24.8607, 67.0011, None, "PK"),
    "lahore": (31.5204, 74.3587, None, "PK"),
    "dhaka": (23.8103, 90.4125, None, "BD"),
    "colombo": (6.9271, 79.8612, None, "LK"),
    "lagos": (6.5244, 3.3792, None, "NG"),
    "accra": (5.6037, -0.1870, None, "GH"),
    "casablanca": (33.5731, -7.5898, None, "MA"),
    "tunis": (36.8065, 10.1815, None, "TN"),
    "amman": (31.9454, 35.9284, None, "JO"),
    "riyadh": (24.7136, 46.6753, None, "SA"),
    "abu dhabi": (24.4539, 54.3773, None, "AE"),
    "lima": (-12.0464, -77.0428, None, "PE"),
    "medellin": (6.2442, -75.5812, None, "CO"),
    "curitiba": (-25.4284, -49.2733, None, "BR"),
    "belo horizonte": (-19.9167, -43.9345, None, "BR"),
    "florianopolis": (-27.5954, -48.5480, None, "BR"),
    "cordoba": (-31.4201, -64.1888, None, "AR"),
    "monterrey": (25.6866, -100.3161, None, "MX"),
    "quito": (-0.1807, -78.4678, None, "EC"),
    "san jose costa rica": (9.9281, -84.0907, None, "CR"),

    # US metros seen in the dropped list
    "mclean": (38.9339, -77.1773, "VA", "US"),
    "boise": (43.6150, -116.2023, "ID", "US"),
    "ann arbor": (42.2808, -83.7430, "MI", "US"),
    "kansas city": (39.0997, -94.5786, "MO", "US"),
    "st louis": (38.6270, -90.1994, "MO", "US"),
    "orlando": (28.5383, -81.3792, "FL", "US"),
    "tampa": (27.9506, -82.4572, "FL", "US"),
    "richmond": (37.5407, -77.4360, "VA", "US"),
    "madison": (43.0731, -89.4012, "WI", "US"),
}


def _fold_accents(text: str) -> str:
    """
    "Kraków" -> "krakow", "Zürich" -> "zurich", "São Paulo" -> "sao paulo".

    Decompose to NFKD so each accented character becomes base letter +
    combining mark, then drop the marks.

    This closes a systematic hole found on live data. The table is keyed in
    ASCII, but job boards publish city names as their inhabitants spell
    them, so *every* accented name missed -- including cities already in the
    table. Kraków, Zürich and München were all being dropped while "krakow",
    "zurich" and "munich" sat right there as keys. It silently removed most
    of continental Europe and Latin America from a map advertised as global.
    """
    if not text:
        return ""
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch)).lower()


# Precomputed once: folding all 80-odd keys on every single posting would be
# wasted work in the hot path of a run that processes thousands.
_FOLDED_HUB_KEYS = sorted(
    ((_fold_accents(k), k) for k in TECH_HUBS),
    key=lambda pair: len(pair[0]),
    reverse=True,
)


# Airport/IATA codes and internal shorthand that boards use as a location.
# Learned from real dropped-location reports, not guessed: "TLV" alone
# accounted for 16 postings.
_LOCATION_ALIASES = {
    "tlv": "tel aviv",
    "sfo": "san francisco",
    "lax": "los angeles",
    "sea": "seattle",
    "yyz": "toronto",
    "yvr": "vancouver",
    "lon": "london",
    "ldn": "london",
    "blr": "bangalore",
    "bom": "mumbai",
    "del": "delhi",
    "sin": "singapore",
    "hkg": "hong kong",
    "syd": "sydney",
    "mel": "melbourne",
    "ams": "amsterdam",
    "ber": "berlin",
    "muc": "munich",
    "cdg": "paris",
    "mad": "madrid",
    "bcn": "barcelona",
    "dub": "dublin",
    "waw": "warsaw",
    "sao": "sao paulo",
    "nyc": "new york",
    "bay area": "san francisco",
    "silicon valley": "san jose",
    "dmv": "washington dc",
}

# "USA (Remote)", "Central - United States", "Remote - US", "US / Canada".
# All of them mean "somewhere in the US, not a specific office", which is
# exactly what the existing "remote" key represents.
_REMOTE_US = re.compile(
    r"^\s*(remote\s*[-–—/]?\s*)?(usa?|united states)\s*[-–—/(]*\s*(remote|anywhere)?\s*\)?\s*$"
    # Compass directions boards use for US sub-regions. "northeast"/"southwest"
    # must come before the bare "east"/"west" alternatives or the shorter one
    # matches first and leaves "north" stranded.
    r"|^\s*(north|south)?(east|west)(ern)?\s*[-–—]\s*(usa?|united states)\s*$"
    r"|^\s*(central|pacific|mountain)\s*[-–—]\s*(usa?|united states)\s*$"
    r"|^\s*(usa?|united states)\s*/\s*canada\s*$",
    re.I,
)


def _normalise_location(text: str) -> str:
    """
    Tidy the shapes job boards actually publish, before matching.

    Every rule here comes from a real dropped-location report rather than
    imagination -- boards write "San Mateo, us" with a lowercase ISO code,
    "TLV" for Tel Aviv, and "USA (Remote)" for no office at all.
    """
    t = text.strip()

    # Lowercase ISO country code as its own comma-separated part:
    # "San Mateo, us" but also "Redwood City, US, California" where the code
    # sits in the middle. Anchoring to the end only (the first version of
    # this) missed the middle case entirely.
    #
    # Deliberately case-sensitive on the lowercase form, plus an explicit
    # allow-list for the uppercase ones that are unambiguous. "US" uppercase
    # is safe; two uppercase letters generally are not, because that's also
    # how US states are written ("Cambridge, MA").
    parts = [p.strip() for p in t.split(",")]
    if len(parts) > 1:
        kept = [
            p for p in parts
            if not (len(p) == 2 and p.islower() and p.isalpha())
            and p.upper() not in {"US", "USA"}
        ]
        if kept:
            t = ", ".join(kept)

    # Whole-string aliases (airport codes, regional shorthand).
    key = re.sub(r"[^a-z0-9 ]", "", t.lower()).strip()
    if key in _LOCATION_ALIASES:
        return _LOCATION_ALIASES[key]

    return t


def geocode_location(raw: str):
    """
    Best-effort match of a free-text location string (as it appears on job
    boards, e.g. "San Francisco, CA" or "Remote - US") to a lat/lon.
    Returns (lat, lon, region, country, matched_city) or None.

    Longest-key-first matching avoids "san jose" being swallowed by a partial
    match on something shorter first.

    Both sides are accent-folded, so a table keyed in ASCII still matches the
    accented spelling a job board actually publishes.
    """
    if not raw:
        return None

    if _REMOTE_US.match(raw.strip()):
        lat, lon, region, country = TECH_HUBS["remote"]
        return lat, lon, region, country, "remote"

    text = _fold_accents(_normalise_location(raw))
    text = re.sub(r"\(.*?\)", "", text)  # strip parenthetical noise
    for folded_key, original_key in _FOLDED_HUB_KEYS:
        if folded_key in text:
            lat, lon, region, country = TECH_HUBS[original_key]
            return lat, lon, region, country, original_key
    return None


# ---------------------------------------------------------------------------
# Country-level fallback, for GDELT news headlines specifically.
#
# Real-world finding (2026-07-26): a live GDELT pull scanned 250 articles and
# matched 0, because requiring a tracked company name AND a known city name
# in the same short headline is too strict -- city names are usually in the
# article body, not the headline. Rather than drop the article, fall back to
# placing the event at the *country's* centroid when a country is named but
# no city is. This trades precision for recall on purpose: several unrelated
# layoffs at the same company in the same country/week will stack on one
# point on the map instead of being geographically distinguishable. That's
# an explicit, accepted tradeoff (chosen over the alternatives of trying
# GDELT's Context API for snippet text, or leaving GDELT mostly silent).
#
# Two different matching strategies are needed here, not one:
#   - Full country names ("Germany", "United States") are unambiguous enough
#     to match case-insensitively as a plain substring.
#   - Bare two-letter codes ("US", "UK") are NOT safe to match the same way:
#     lowercase "us" is one of the most common words in English ("layoffs
#     hit us hard"), so a case-insensitive substring match on it would
#     produce mostly false positives. These are matched case-sensitively
#     (i.e. only the actual acronym, not the pronoun) with a word-boundary
#     regex so they don't match inside a longer token either.
COUNTRY_NAME_HINTS = {
    "united states": "US", "united kingdom": "GB", "great britain": "GB",
    "germany": "DE", "france": "FR", "canada": "CA", "india": "IN",
    "australia": "AU", "japan": "JP", "singapore": "SG", "israel": "IL",
    "netherlands": "NL", "the netherlands": "NL", "sweden": "SE", "poland": "PL", "ireland": "IE",
    "spain": "ES", "china": "CN", "brazil": "BR", "italy": "IT",
    "south korea": "KR", "switzerland": "CH", "mexico": "MX", "russia": "RU",
    "u.s.": "US", "u.k.": "GB",
    # Countries seen arriving as bare names in live geocode-loss reports.
    # Without a hint here they fell through to "unresolvable city gap", so
    # the report kept asking for "Greece" to be added to the city table.
    "greece": "GR", "portugal": "PT", "norway": "NO", "denmark": "DK",
    "finland": "FI", "estonia": "EE", "lithuania": "LT", "latvia": "LV",
    "austria": "AT", "belgium": "BE", "czech": "CZ", "czechia": "CZ",
    "romania": "RO", "hungary": "HU", "slovakia": "SK", "slovenia": "SI",
    "croatia": "HR", "serbia": "RS", "bulgaria": "BG", "turkey": "TR",
    "united arab emirates": "AE", "qatar": "QA", "saudi arabia": "SA",
    "egypt": "EG", "nigeria": "NG", "kenya": "KE", "south africa": "ZA",
    "philippines": "PH", "indonesia": "ID", "malaysia": "MY", "vietnam": "VN",
    "thailand": "TH", "taiwan": "TW", "hong kong": "HK", "new zealand": "NZ",
    "argentina": "AR", "chile": "CL", "colombia": "CO", "peru": "PE",
    "costa rica": "CR", "panama": "PA", "ecuador": "EC",
    # Local-language country names boards publish untranslated.
    "nederland": "NL", "deutschland": "DE", "espana": "ES",
    "polska": "PL", "osterreich": "AT", "sverige": "SE",
    "uruguay": "UY", "iceland": "IS",
}

# Case-sensitive, word-boundary-only: too ambiguous to match loosely.
COUNTRY_STRICT_TOKEN_HINTS = {
    "US": "US",
    "UK": "GB",
}

# ---------------------------------------------------------------------------
# US state centroids.
#
# Why this exists: `warn_fetcher.py` has always had a fallback of the shape
#   geocode_location(city_and_state) or geocode_location(state)
# and the second half never once worked, because nothing here could resolve a
# US state. Every WARN filing in a town outside the ~309-city table was
# therefore dropped outright. Measured on three live state datasets
# (California, Texas, Oregon): 4,372 official filings in, 2,065 events out.
# Mass layoffs happen in Kerrville and Coos Bay far more than in tech hubs,
# so the losses were not a long tail -- they were the majority.
#
# These are deliberately NOT wired into the general `geocode_location`.
# Bare two-letter state codes are the same ambiguity trap already documented
# above for country codes: "OR" is the word "or", and "IN", "ME", "OK", "HI",
# "DE" and "LA" are all ordinary words or other places. Matching them loosely
# inside free text would produce confident nonsense. `geocode_us_state` is
# used only where the value came from a column explicitly meaning "state", or
# from an explicit single-state hint -- contexts with no ambiguity to get
# wrong.
US_STATE_CENTROIDS = {
    "AL": (32.806671, -86.791130), "AK": (61.370716, -152.404419),
    "AZ": (33.729759, -111.431221), "AR": (34.969704, -92.373123),
    "CA": (36.116203, -119.681564), "CO": (39.059811, -105.311104),
    "CT": (41.597782, -72.755371), "DE": (39.318523, -75.507141),
    "DC": (38.897438, -77.026817), "FL": (27.766279, -81.686783),
    "GA": (33.040619, -83.643074), "HI": (21.094318, -157.498337),
    "ID": (44.240459, -114.478828), "IL": (40.349457, -88.986137),
    "IN": (39.849426, -86.258278), "IA": (42.011539, -93.210526),
    "KS": (38.526600, -96.726486), "KY": (37.668140, -84.670067),
    "LA": (31.169546, -91.867805), "ME": (44.693947, -69.381927),
    "MD": (39.063946, -76.802101), "MA": (42.230171, -71.530106),
    "MI": (43.326618, -84.536095), "MN": (45.694454, -93.900192),
    "MS": (32.741646, -89.678696), "MO": (38.456085, -92.288368),
    "MT": (46.921925, -110.454353), "NE": (41.125370, -98.268082),
    "NV": (38.313515, -117.055374), "NH": (43.452492, -71.563896),
    "NJ": (40.298904, -74.521011), "NM": (34.840515, -106.248482),
    "NY": (42.165726, -74.948051), "NC": (35.630066, -79.806419),
    "ND": (47.528912, -99.784012), "OH": (40.388783, -82.764915),
    "OK": (35.565342, -96.928917), "OR": (44.572021, -122.070938),
    "PA": (40.590752, -77.209755), "RI": (41.680893, -71.511780),
    "SC": (33.856892, -80.945007), "SD": (44.299782, -99.438828),
    "TN": (35.747845, -86.692345), "TX": (31.054487, -97.563461),
    "UT": (40.150032, -111.862434), "VT": (44.045876, -72.710686),
    "VA": (37.769337, -78.169968), "WA": (47.400902, -121.490494),
    "WV": (38.491226, -80.954453), "WI": (44.268543, -89.616508),
    "WY": (42.755966, -107.302490), "PR": (18.220833, -66.590149),
}

US_STATE_NAMES = {
    "alabama": "AL", "alaska": "AK", "arizona": "AZ", "arkansas": "AR",
    "california": "CA", "colorado": "CO", "connecticut": "CT",
    "delaware": "DE", "district of columbia": "DC", "washington dc": "DC",
    "florida": "FL", "georgia": "GA", "hawaii": "HI", "idaho": "ID",
    "illinois": "IL", "indiana": "IN", "iowa": "IA", "kansas": "KS",
    "kentucky": "KY", "louisiana": "LA", "maine": "ME", "maryland": "MD",
    "massachusetts": "MA", "michigan": "MI", "minnesota": "MN",
    "mississippi": "MS", "missouri": "MO", "montana": "MT",
    "nebraska": "NE", "nevada": "NV", "new hampshire": "NH",
    "new jersey": "NJ", "new mexico": "NM", "new york": "NY",
    "north carolina": "NC", "north dakota": "ND", "ohio": "OH",
    "oklahoma": "OK", "oregon": "OR", "pennsylvania": "PA",
    "rhode island": "RI", "south carolina": "SC", "south dakota": "SD",
    "tennessee": "TN", "texas": "TX", "utah": "UT", "vermont": "VT",
    "virginia": "VA", "washington": "WA", "west virginia": "WV",
    "wisconsin": "WI", "wyoming": "WY", "puerto rico": "PR",
}


def geocode_us_state(raw: str):
    """
    Resolve a US state to its centroid. Returns
    (lat, lon, code, "US", "state:<code>") or None.

    Only for values that are already known to *be* a state -- see the note
    above on why this is not part of general free-text geocoding.

    A state centroid is a real loss of precision, not a free win: every
    unplaceable filing in Texas lands on the same point. Callers are expected
    to record that (see `location_precision` on Event) so the map can show it
    honestly rather than implying a filing happened in the middle of a field.
    """
    if not raw:
        return None
    text = str(raw).strip()
    if not text:
        return None

    code = text.upper()
    if code in US_STATE_CENTROIDS:
        lat, lon = US_STATE_CENTROIDS[code]
        return lat, lon, code, "US", f"state:{code}"

    code = US_STATE_NAMES.get(_fold_accents(text.lower()))
    if code:
        lat, lon = US_STATE_CENTROIDS[code]
        return lat, lon, code, "US", f"state:{code}"
    return None

COUNTRY_CENTROIDS = {
    "US": (39.8283, -98.5795), "GB": (54.0, -2.0), "DE": (51.1657, 10.4515),
    "FR": (46.2276, 2.2137), "CA": (56.1304, -106.3468), "IN": (20.5937, 78.9629),
    "AU": (-25.2744, 133.7751), "JP": (36.2048, 138.2529), "SG": (1.3521, 103.8198),
    "IL": (31.0461, 34.8516), "NL": (52.1326, 5.2913), "SE": (60.1282, 18.6435),
    "PL": (51.9194, 19.1451), "IE": (53.4129, -8.2439), "ES": (40.4637, -3.7492),
    "CN": (35.8617, 104.1954), "BR": (-14.2350, -51.9253), "IT": (41.8719, 12.5674),
    "KR": (35.9078, 127.7669), "CH": (46.8182, 8.2275), "MX": (23.6345, -102.5528),
    "RU": (61.5240, 105.3188),
    # Added after live reports showed these arriving as bare country names
    # and being filed as unresolvable city gaps rather than country-only.
    "GR": (39.0742, 21.8243), "PT": (39.3999, -8.2245), "NO": (60.4720, 8.4689),
    "DK": (56.2639, 9.5018), "FI": (61.9241, 25.7482), "EE": (58.5953, 25.0136),
    "LT": (55.1694, 23.8813), "LV": (56.8796, 24.6032), "AT": (47.5162, 14.5501),
    "BE": (50.5039, 4.4699), "CZ": (49.8175, 15.4730), "RO": (45.9432, 24.9668),
    "HU": (47.1625, 19.5033), "SK": (48.6690, 19.6990), "SI": (46.1512, 14.9955),
    "HR": (45.1000, 15.2000), "RS": (44.0165, 21.0059), "BG": (42.7339, 25.4858),
    "TR": (38.9637, 35.2433), "AE": (23.4241, 53.8478), "QA": (25.3548, 51.1839),
    "SA": (23.8859, 45.0792), "EG": (26.8206, 30.8025), "NG": (9.0820, 8.6753),
    "KE": (-0.0236, 37.9062), "ZA": (-30.5595, 22.9375), "PH": (12.8797, 121.7740),
    "ID": (-0.7893, 113.9213), "MY": (4.2105, 101.9758), "VN": (14.0583, 108.2772),
    "TH": (15.8700, 100.9925), "TW": (23.6978, 120.9605), "HK": (22.3193, 114.1694),
    "NZ": (-40.9006, 174.8860), "AR": (-38.4161, -63.6167), "CL": (-35.6751, -71.5430),
    "CO": (4.5709, -74.2973), "PE": (-9.1900, -75.0152), "UY": (-32.5228, -55.7658),
    "IS": (64.9631, -19.0208),
    "CR": (9.7489, -83.7534), "PA": (8.5380, -80.7821), "EC": (-1.8312, -78.1834),
    "LU": (49.8153, 6.1296), "OM": (21.4735, 55.9754), "KW": (29.3117, 47.4818),
    "PK": (30.3753, 69.3451), "BD": (23.6850, 90.3563), "LK": (7.8731, 80.7718),
    "GH": (7.9465, -1.0232), "MA": (31.7917, -7.0926), "TN": (33.8869, 9.5375),
    "JO": (30.5852, 36.2384),
}


def match_country(raw: str):
    """
    Country-level fallback for text where geocode_location() found no known
    city. Returns (lat, lon, None, country_code, "country:<code>") or None.

    The synthetic city_key ("country:US") is distinct from any real
    TECH_HUBS key by construction, so callers grouping/deduping on city_key
    can't accidentally collide a country-level match with a real city match.
    """
    if not raw:
        return None
    lower = raw.lower()
    # A hint whose code has no centroid is skipped rather than raising.
    # Adding a name to COUNTRY_NAME_HINTS without the matching entry in
    # COUNTRY_CENTROIDS used to KeyError here -- which meant a one-line
    # config edit could bring down every ingestion pipeline at once.
    for name, code in COUNTRY_NAME_HINTS.items():
        if name in lower and code in COUNTRY_CENTROIDS:
            lat, lon = COUNTRY_CENTROIDS[code]
            return lat, lon, None, code, f"country:{code}"
    for token, code in COUNTRY_STRICT_TOKEN_HINTS.items():
        if code not in COUNTRY_CENTROIDS:
            continue
        if re.search(rf"\b{re.escape(token)}\b", raw):  # case-sensitive on purpose
            lat, lon = COUNTRY_CENTROIDS[code]
            return lat, lon, None, code, f"country:{code}"
    return None


# ---------------------------------------------------------------------------
# Optional Nominatim fallback, for locations the static table above misses.
#
# Off by default (set NOMINATIM_FALLBACK=1 to enable) because:
#   1. It needs live internet access this sandbox doesn't have, so it can't
#      be verified end-to-end here -- only unit-tested with a mocked HTTP
#      call (see tests/test_geocode_fallback.py).
#   2. Nominatim's usage policy caps free use at 1 request/second and asks
#      for a descriptive User-Agent -- both are handled below, but it still
#      means "not free to hammer in production," unlike the static table.
#   3. Ingestion pipelines should stay deterministic/offline-safe by default
#      so tests don't depend on network access or a third party's uptime.
#
# Results are cached to disk (geocode_cache.json next to this file) so a
# given city string is only ever looked up once, ever -- including caching
# "not found" (as null) so a bad/unmappable string doesn't get re-queried
# on every ingestion run.
# ---------------------------------------------------------------------------
import json
import os
import time

NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"
NOMINATIM_USER_AGENT = "jobmap-mvp/0.1 (pet project; set a real contact before real traffic)"
MIN_SECONDS_BETWEEN_CALLS = 1.1  # stay under Nominatim's 1 req/sec policy with margin

_CACHE_PATH = os.path.join(os.path.dirname(__file__), "..", "data", "geocode_cache.json")
_last_call_at = 0.0


def _load_cache():
    try:
        with open(_CACHE_PATH, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def _save_cache(cache: dict):
    try:
        os.makedirs(os.path.dirname(_CACHE_PATH), exist_ok=True)
        with open(_CACHE_PATH, "w", encoding="utf-8") as f:
            json.dump(cache, f, indent=2)
    except OSError:
        pass  # cache is a nice-to-have, never worth crashing ingestion over


def _respect_rate_limit():
    global _last_call_at
    elapsed = time.time() - _last_call_at
    if elapsed < MIN_SECONDS_BETWEEN_CALLS:
        time.sleep(MIN_SECONDS_BETWEEN_CALLS - elapsed)
    _last_call_at = time.time()


def _nominatim_http_get(query: str):
    """
    Isolated so tests can monkeypatch this one function instead of mocking
    the whole `requests` library.
    """
    import requests
    resp = requests.get(
        NOMINATIM_URL,
        # addressdetails=1 gets us a proper ISO-3166 alpha-2 country_code,
        # so results here stay consistent with the "US"/"GB"/"DE"-style
        # codes used throughout TECH_HUBS and the rest of the app -- a raw
        # display_name parse would instead yield "United States", which
        # would silently break the API's `country` filter.
        params={"q": query, "format": "json", "limit": 1, "addressdetails": 1},
        headers={"User-Agent": NOMINATIM_USER_AGENT},
        timeout=10,
    )
    resp.raise_for_status()
    return resp.json()


def geocode_with_fallback(raw: str, use_nominatim: bool = None):
    """
    Same return shape as geocode_location: (lat, lon, region, country, label)
    or None. Tries the free static table first; only falls back to Nominatim
    if that misses AND the fallback is enabled (env NOMINATIM_FALLBACK=1, or
    pass use_nominatim=True explicitly).
    """
    hit = geocode_location(raw)
    if hit:
        return hit

    if use_nominatim is None:
        use_nominatim = os.getenv("NOMINATIM_FALLBACK", "") == "1"
    if not use_nominatim or not raw:
        return None

    cache = _load_cache()
    key = raw.strip().lower()
    if key in cache:
        cached = cache[key]
        if cached is None:
            return None
        return cached["lat"], cached["lon"], cached["region"], cached["country"], "nominatim:cached"

    try:
        _respect_rate_limit()
        results = _nominatim_http_get(raw)
    except Exception as e:
        print(f"[geocode] Nominatim lookup failed for {raw!r}: {e}")
        return None

    if not results:
        cache[key] = None
        _save_cache(cache)
        return None

    top = results[0]
    lat, lon = float(top["lat"]), float(top["lon"])
    country_code = (top.get("address", {}).get("country_code") or "").upper() or None
    cache[key] = {"lat": lat, "lon": lon, "region": None, "country": country_code}
    _save_cache(cache)
    return lat, lon, None, country_code, "nominatim"
