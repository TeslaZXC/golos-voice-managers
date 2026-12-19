# если Docker Hub недоступен: PYTHON_IMAGE=mirror.gcr.io/library/python:3.12-slim (официальное зеркало Google)
ARG PYTHON_IMAGE=python:3.12-slim
FROM ${PYTHON_IMAGE}

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTHONUTF8=1 \
    APP_HOST=0.0.0.0 APP_PORT=8080 APP_DATA=/data APP_NO_BROWSER=1
WORKDIR /srv

COPY requirements.txt .
RUN grep -v '^pytest' requirements.txt > run.txt && pip install --no-cache-dir -r run.txt

COPY app app
COPY run.py .
COPY ["Голоса Google", "Голоса Google"]
COPY ["Голоса ElevenLabs", "Голоса ElevenLabs"]

# программа работает не от root и пишет только в /data
RUN useradd --system --uid 10001 voicebot && mkdir /data && chown voicebot /data
USER voicebot
VOLUME /data
EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s \
    CMD python -c "import urllib.request as u; u.urlopen('http://127.0.0.1:8080/', timeout=4)"
CMD ["python", "run.py"]
