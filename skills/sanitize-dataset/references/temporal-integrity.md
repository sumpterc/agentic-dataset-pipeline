# Temporal integrity

Use `available_at` for point-in-time eligibility: the earliest timestamp at which the exact revision could have been known to the modeled user. Keep `event_time` and `published_at` separately.

Group all revisions or linked observations that could leak the same answer. Evaluation labels must be generated strictly after the feature cutoff and according to a declared horizon. Adjustments, restatements, corrected filings, and constituent histories must be as-of reconstructed.

Audit split boundaries, timezone normalization, trading calendars, after-hours availability, embargoes, late feeds, and revisions. A current API response is not evidence of what the API returned historically.
