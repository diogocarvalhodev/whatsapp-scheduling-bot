.PHONY: check scenario

check:
	@uv run --locked --quiet python scripts/check.py

# Full Compose run against the local simulator. Not part of check: it builds images.
scenario:
	@uv run --locked --quiet python -m scripts.scenario
