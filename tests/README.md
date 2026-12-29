# Social Plugin Tests

Unit tests for the social plugin, isolated from Pylon runtime.

## Quick Start

```bash
cd centry/pylon_main/plugins/social
python3 tests/run_tests.py -v
```

### Against a real Postgres

The folder and survey integration tests run on in-memory SQLite by default. To run them on Postgres (JSONB
accessors, `now()` and the session time zone behave differently there), point them at an empty scratch
database. The tests create the `p_1` and `p_2` tenant schemas and their tables in it:

```bash
SOCIAL_TEST_PG_DSN=postgresql+psycopg2://user:password@host:5432/scratch_db python3 tests/run_tests.py -q
```

Use a database you can throw away: the survey tests delete every row of the survey tables.

## Test Structure

```
tests/
├── run_tests.py          # Entry point - installs Pylon stubs before pytest
├── pytest.ini            # Pytest configuration
├── conftest.py           # Auto-markers based on directory
├── requirements-dev.txt  # Test dependencies
├── fixtures/
│   └── helpers.py        # Module loading utilities
└── unit/
    ├── test_image_utils.py     # sizeof_fmt, SUPPORTED_FORMATS
    └── test_pydantic_models.py # FeedbackModel validation
```

## Running Tests

```bash
# All tests
python3 tests/run_tests.py -v

# Unit tests only
python3 tests/run_tests.py -m unit -v

# Specific file
python3 tests/run_tests.py unit/test_image_utils.py -v
```

## Test Count

- **Unit tests**: 26 (image_utils, pydantic model validation)
