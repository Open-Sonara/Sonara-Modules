# Listening Journal, an example Sonara module.
#
# Build from the root of the Sonara repository (it installs the SDK from sdk/python):
#   docker build -f examples/sonara-example-module/Dockerfile -t sonara-listening-journal .
# In a repository of your own, replace the two SDK lines with `RUN pip install --no-cache-dir sonara-sdk`.

FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    JOURNAL_DATA_DIR=/data \
    JOURNAL_PORT=8080

COPY sdk/python /tmp/sonara-sdk
RUN pip install --no-cache-dir /tmp/sonara-sdk && rm -rf /tmp/sonara-sdk

RUN useradd --system --uid 10001 --home-dir /app journal \
    && mkdir -p /data && chown journal /data
WORKDIR /app
COPY examples/sonara-example-module/manifest.json ./manifest.json
COPY examples/sonara-example-module/frontend ./frontend
COPY examples/sonara-example-module/module ./module

USER journal
VOLUME ["/data"]
EXPOSE 8080
HEALTHCHECK --interval=60s --timeout=5s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/manifest.json', timeout=4)"
CMD ["python", "-m", "module.main"]
