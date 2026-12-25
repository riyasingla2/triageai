FROM python:3.13-slim
RUN apt-get update && apt-get install -y --no-install-recommends git && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY pyproject.toml README.md ./
COPY triageai ./triageai
RUN pip install --no-cache-dir .
RUN useradd --create-home app && mkdir -p /app/results && chown app /app/results
USER app
# The clone is mounted from the host and owned by another user.
RUN git config --global --add safe.directory /repo
CMD ["uvicorn", "triageai.api:app", "--host", "0.0.0.0", "--port", "8000"]
