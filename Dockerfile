# matrix-panel: one small image, standard-library Python only.
FROM python:3.13-slim
RUN useradd --system --uid 10001 --home /data panel && mkdir -p /data && chown panel /data
WORKDIR /app
COPY panel/ panel/
USER panel
ENV PANEL_DB=/data/panel.db \
    PANEL_BIND=0.0.0.0 \
    PANEL_PORT=8090 \
    PYTHONUNBUFFERED=1
EXPOSE 8090
CMD ["python", "-m", "panel"]
