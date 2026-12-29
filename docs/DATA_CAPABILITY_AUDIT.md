# Data Capability Audit

Purpose: document the GRID data capabilities demonstrated by the selected professional VALORANT Haven game, and distinguish those data capabilities from application features that are not yet implemented or validated.

## Scope and evidence

This report uses only the verified aggregate results supplied for one selected Haven game and the official GRID event-feed and ability-supplement documentation. The actual feed was not re-read for this document update. These results establish neither coverage nor behavior for every GRID series.

## Main feed

| Measure | Verified result |
|---|---:|
| Envelopes | 4,770 |
| Individual events | 4,967 |
| Full-state events | 302 |
| Partial-state events | 4,663 |
| Selected game attributed | 1 |
| Malformed records | 0 |
| Duplicate sequence numbers | 0 |
| Sequence regressions | 0 |

GRID documents each envelope as carrying one or more events at a shared `occurredAt`. A `seriesState` is a complete snapshot only when `includesFullState` is true; a false value means the state is partial. These totals describe the selected feed only. The supplied full- and partial-state counts sum to 4,965, so the state classification of the other two events is not established by the provided results.

## Point-in-time position coverage

| Measure | Verified result |
|---|---:|
| Valid x/y position fields | 18,790 |
| Unique player/timestamp observations | 15,410 |
| Distinct players with positions | 10 |
| Distinct timestamps with positions | 1,541 |
| Players present at every timestamp | All 10 |
| Repeated occurrences within the same source | 3,380 |
| Conflicting coordinates | 0 |

These are time-associated position values, not proof of independently sampled movement. A position in a full state is part of the state snapshot at that envelope time; the GRID documentation does not promise that an unchanged value represents a new movement sample. The matching of all ten players at every one of the 1,541 timestamps is verified for this game only.

## Recorded coordinate changes and temporal coverage

The audit compares consecutive positions only when they have reliable context in the same game and round and their timestamps are no more than five seconds apart. The five-second limit is a project comparison threshold, not a GRID sampling guarantee. It excludes long intervals from the changed/unchanged comparison without removing their point-in-time positions from coverage. No coordinate comparison is made across round or game boundaries.

| Within-round interval measure | Verified result |
|---|---:|
| Total position intervals | 15,160 |
| Median interval | 0.606 seconds |
| P90 interval | 5.233 seconds |
| P95 interval | 7.309 seconds |
| Maximum interval | 73.192 seconds |
| Intervals longer than five seconds | 1,620 |
| Intervals longer than ten seconds | 400 |

Of the 13,540 intervals eligible for coordinate comparison, 5,422 had different endpoint coordinates and 8,118 had identical endpoint coordinates. “Changed” means only that the recorded endpoint values differed; “unchanged” means only that those values matched. Neither label describes the path between endpoints or proves continuous movement. Long and sparse intervals limit the tactical conclusions that can be drawn from position changes.

## Ability supplement

| Measure | Verified result |
|---|---:|
| Selected-game supplement records | 820 |
| Records with `quality=ok` | 820 |
| Valid interpolated positions | 820 |
| Successfully joined to main GRID events | 764 |
| Unmatched records that had a `grid_event_id` | 0 |
| Conflicting joins | 0 |

GRID documentation describes supplement positions as cast-centered values interpolated from surrounding movement frames. It defines `quality=ok` as having both frames within the applicable distance limit (normally 500 ms, or 1,200 ms for documented low-rate series). The selected series' applicable frame rate is not specified in the supplied results. The 764 successful joins can be associated with main-feed ability events; the supplied aggregates do not explain why the remaining 56 records were not counted as joined. These cast-centered values do not provide continuous tracking of all players.

## Coordinate bounds and map assets

Complete finite playable bounds were recognized, and all 15,410 unique positions fell within those bounds using inclusive comparisons. The bounds make coordinate normalization mathematically possible. They do not determine the visual orientation or provide actual wall geometry. The GRID state documentation does not supply map artwork or establish its license. A tactical-map overlay therefore still requires a suitably licensed map image and a visually calibrated transform; the calibration must be validated independently.

## Data-supported V1 capabilities

The selected game's data supports the following capabilities as **data-backed candidates**, not claims that the application already implements them:

- Display point-in-time player positions at the observed timestamps, alongside associated event and round context.
- Compare recorded position endpoints within a round when the gap is at most five seconds, while exposing excluded long gaps and context boundaries.
- Display ability-cast positions for supplement records, with successful event joins identified separately from unjoined records.
- Normalize positions into a map coordinate frame once orientation is visually calibrated and a licensed map asset is available.
- Present findings as evidence-backed observations and hypotheses for coach review, with the evidence and uncertainty kept visible.

## Deferred or unvalidated capabilities

- Continuous movement tracking, interpolation across long gaps, or claims that every state position is a fresh movement sample.
- Generalized ingestion and reconstruction across all GRID series, sessions, feed reversals, restarted games, invalid sessions, and feed gaps. GRID's documentation describes these cases; this selected-game result does not validate their handling across the dataset.
- Automated tactical-mistake detection, exact death causation, or definitive/perfect alternative decisions. These require separate analytical rules, validation, and coach review.
- Ability landing locations or complete projectile/utility trajectories. GRID's supplement documentation says landing locations are not provided.
- A production-ready tactical map overlay before visual calibration, wall geometry, artwork sourcing, and licensing are resolved.

## Sources

- Official GRID starter README: “The GRID event format,” “VALORANT ability supplement,” and “Data caveats.”
- Official ability supplement README: “Fields,” “Quality,” “Low-rate series,” and “Caveats.”
- Selected-match aggregate results supplied for this audit.
