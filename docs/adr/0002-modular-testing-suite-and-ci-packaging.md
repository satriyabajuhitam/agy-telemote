# 0002: Modular Testing Suite & CI Packaging Standard

All previous verifications were standalone scripts placed in `scratch/` which was gitignored, leaving contributors with zero tracked tests and no CI pipeline.

We standardized on `pytest` and `pytest-asyncio` in `tests/`, `ruff` for code quality checks, `pyproject.toml` with standard dependency metadata, and established GitHub Actions CI matrix (`.github/workflows/ci.yml`) alongside Docker packaging.

## Consequences

- Continuous verification on every pull request.
- Seamless onboarding for external contributors receiving access to the GitHub repository.
