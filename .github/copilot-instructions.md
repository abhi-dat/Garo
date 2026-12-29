# Copilot Engineering Principles

- Separate ingestion, reconstruction, analysis, and presentation.
- Stream compressed GRID feeds instead of loading entire datasets into memory.
- Preserve source event IDs and timestamps.
- Handle full snapshots and partial state updates correctly.
- Account for event reversals and feed sessions.
- Never fabricate missing player positions.
- Separate observed facts from analytical inferences.
- Every finding must contain traceable evidence.
- Prefer deterministic analytical rules.
- Write tests for core processing logic.
- Never commit GRID data or extracted datasets.
- Avoid unnecessary dependencies and infrastructure.
