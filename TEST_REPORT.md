# Test Report

- Python syntax compilation: passed
- FastAPI application import: passed
- API upload/background-job smoke test with mock LLM: passed
- Unit tests: 10 passed

Covered cases:

1. FS uses the next natural day.
2. SF inclusive-date formula.
3. Multiple predecessors use the latest applicable constraint.
4. Lowest-confidence LLM relation is removed to repair a cycle.
5. Pure explicit cycles stop scheduling.
6. Parent phase dates summarize child tasks.
7. Positive-duration node task creates a 0-day completion milestone.
8. Exact duplicates merge while regional tasks remain separate.
9. Construction schedule pages score above material plans.
10. Candidate page selection expands to neighboring pages.

Real DeepSeek API and RapidOCR accuracy require the user's API key and deployment environment, so they were not exercised in this offline test environment.
