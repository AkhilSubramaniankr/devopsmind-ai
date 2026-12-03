FROM python:3.11-slim

RUN python -m pip install --no-cache-dir --disable-pip-version-check pytest

WORKDIR /workspace
USER 65534:65534
