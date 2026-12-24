# aivis: AI search visibility tracker, for scheduled runs on a server or in CI.
# (For use with Claude, install it locally and add `aivis mcp` to Claude; see the README.)
#   docker build -t aivis .
#   docker run --rm --user "$(id -u):$(id -g)" -v "$PWD:/work" -e OPENROUTER_API_KEY aivis run --summary
# Keys are passed at run time (env vars or *_FILE secrets). Never bake them into the image.
# --user makes the container run as you, so it can write ./data and read your owner-only files.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    AIVIS_CONFIG=/work/config.yaml \
    AIVIS_DB=/work/data/aivis.db \
    HOME=/tmp

WORKDIR /src
COPY pyproject.toml README.md ./
COPY aivis ./aivis
RUN pip install . && rm -rf /src

RUN useradd --create-home --uid 10001 aivis && mkdir -p /work && chown aivis /work
USER aivis
WORKDIR /work

ENTRYPOINT ["aivis"]
CMD ["--help"]
