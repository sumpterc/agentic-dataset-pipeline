# Changelog

All notable changes to Dataset Factory are documented here. This project follows semantic versioning.

## 0.2.0 - 2026-08-16

- Added the generic autonomous dataset-creation workflow and portable agent skills.
- Added bounded bulk crawling, mixed-type extraction, rights controls, sanitation, deduplication, leakage-safe splits, native ChatML, capability evaluations, and publish-readiness artifacts.
- Added the authenticated localhost dashboard and MCP service.
- Kept language- and subject-specific implementations out of the repository; trusted external packages can opt into the generic plugin contracts.
- Added public-network enforcement for HTTP, crawl, redirect, and Git acquisition.
- Added hashed dependency lockfiles, an immutable Docker base, and a domain-neutral release wheel.
