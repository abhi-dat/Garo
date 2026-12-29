# Decision Review

Decision Review is a planned VALORANT post-match tactical analysis platform for coaches. The initial project structure separates a Python API and processing service from a Next.js web application.

This repository contains scaffolding only. GRID data capabilities have not yet been validated, and no match data or extracted events belong in this repository.

## Project areas

- `apps/web`: Next.js App Router frontend scaffold.
- `services/api`: Python API and processing package scaffold.
- `docs`: Product, architecture, methodology, testing, risk, and workflow notes.
- `fixtures/synthetic`: Synthetic fixtures only.

## Development

Use Python 3.12+ for the API service and Node.js compatible with the selected Next.js release for the web application. Install project dependencies using the package manager of your choice after reviewing the manifests.

## TODO

- Document verified local setup and development commands.
- Define the first development milestone after data capability validation.
