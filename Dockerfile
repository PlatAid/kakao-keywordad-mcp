# Kakao Keyword Ads MCP — Cloud Run image
FROM python:3.13-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    KAKAO_MCP_TRANSPORT=http

WORKDIR /app

# Install deps first for layer caching.
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --upgrade pip && pip install ".[gcp]"

# Cloud Run injects PORT (default 8080); server reads it in main().
EXPOSE 8080

CMD ["kakao-keywordad-mcp"]
