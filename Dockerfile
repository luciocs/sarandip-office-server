FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
RUN pip install . && useradd --system --uid 10001 sarandip && mkdir /data && chown sarandip /data
USER sarandip
ENV SARANDIP_HOST=0.0.0.0 SARANDIP_DATABASE_PATH=/data/office.db
VOLUME /data
EXPOSE 8741
HEALTHCHECK CMD python -c "import urllib.request as u; u.urlopen('http://127.0.0.1:8741/health', timeout=3)"
CMD ["sarandip-office"]
