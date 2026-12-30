FROM python:3.13.18-slim-bookworm@sha256:e7eb637a371cde6969075753238611dfda78dc9eeea4b5790708ebf4f1addee7 AS builder
ARG PIP_INDEX_URL=https://pypi.org/simple
WORKDIR /app
COPY requirements.txt .
RUN python -m venv /app/.venv \
    && /app/.venv/bin/pip install --index-url "${PIP_INDEX_URL}" --no-cache-dir \
      --require-hashes --only-binary=:all: -r requirements.txt

FROM python:3.13.18-slim-bookworm@sha256:e7eb637a371cde6969075753238611dfda78dc9eeea4b5790708ebf4f1addee7 AS runtime
ENV PATH="/app/.venv/bin:${PATH}" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8000
RUN addgroup --system mcp && adduser --system --ingroup mcp mcp
WORKDIR /app
COPY --from=builder /app/.venv /app/.venv
COPY m_tools ./m_tools
USER mcp
EXPOSE 8000
CMD ["python", "-m", "m_tools"]
