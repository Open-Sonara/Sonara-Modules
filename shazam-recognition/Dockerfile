# Shazam recognition (unofficial), an official Sonara module.
#
#   docker build -t sonara-shazam-recognition shazam-recognition
#
# The SDK comes from Open-Sonara/Sonara-SDK; pin it with --build-arg SONARA_SDK_REF=<tag or commit>.

FROM python:3.12-slim

ARG SONARA_SDK_REF=main
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    SHAZAM_PORT=8080

RUN pip install --no-cache-dir \
    "sonara-sdk @ https://github.com/Open-Sonara/Sonara-SDK/archive/${SONARA_SDK_REF}.zip#subdirectory=python" \
    "shazamio>=0.9,<0.10"

RUN useradd --system --uid 10001 --home-dir /app shazam
WORKDIR /app
COPY manifest.json ./manifest.json
COPY module ./module

USER shazam
EXPOSE 8080
HEALTHCHECK --interval=60s --timeout=5s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/manifest.json', timeout=4)"
CMD ["python", "-m", "module.main"]
