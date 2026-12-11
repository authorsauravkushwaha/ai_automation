# HINATA - local-first assistant (alpha)
# Default command runs the no-model hero workflow demo.
#
# Build:
#   docker build -t hinata .
# Run demo (no model, no network needed after build):
#   docker run --rm hinata
# Run interactive no-model CLI:
#   docker run --rm -it hinata python -m hinata --no-llm
# Run tests:
#   docker run --rm hinata python scripts/run_tests.py

FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

COPY pyproject.toml README.md LICENSE ./
COPY hinata ./hinata
COPY scripts ./scripts
COPY docs ./docs
COPY examples ./examples
COPY config.minimal.example.toml config.example.toml ./

RUN python -m pip install --upgrade pip && \
    python -m pip install -e .

# Non-root user for safety
RUN useradd -m -u 1000 hinata && chown -R hinata:hinata /app
USER hinata

# Default: reproducible no-model hero workflow demo
CMD ["python", "-m", "hinata", "demo"]
