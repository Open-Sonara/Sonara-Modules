# Listening Journal, an example Sonara module.
#
#   docker build -t sonara-listening-journal listening-journal
#
# The SDK comes from Open-Sonara/Sonara-SDK; pin it with --build-arg SONARA_SDK_REF=<tag or commit>.

FROM python:3.12-slim

ARG SONARA_SDK_REF=main
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    JOURNAL_DATA_DIR=/data \
    JOURNAL_PORT=8080

RUN pip install --no-cache-dir \
    "sonara-sdk @ https://github.com/Open-Sonara/Sonara-SDK/archive/${SONARA_SDK_REF}.zip#subdirectory=python"

RUN useradd --system --uid 10001 --home-dir /app journal \
    && mkdir -p /data && chown journal /data
WORKDIR /app
COPY manifest.json ./manifest.json
COPY frontend ./frontend
COPY module ./module

USER journal
VOLUME ["/data"]
EXPOSE 8080
HEALTHCHECK --interval=60s --timeout=5s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/manifest.json', timeout=4)"
CMD ["python", "-m", "module.main"]
