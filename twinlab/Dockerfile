FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app
RUN useradd --create-home --uid 10001 twinlab
COPY --chown=twinlab:twinlab twinlab /app/twinlab

USER twinlab
ENTRYPOINT ["python", "-m", "twinlab"]
