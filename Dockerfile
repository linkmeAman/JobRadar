FROM python:3.14-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

RUN apt-get update \
    && apt-get install --no-install-recommends -y \
        libgl1 \
        libglib2.0-0 \
        tesseract-ocr \
        tesseract-ocr-eng \
    && rm -rf /var/lib/apt/lists/*

ENV TESSDATA_PREFIX=/usr/share/tesseract-ocr/5/tessdata/

COPY requirements.txt requirements-jobspy.txt ./
RUN pip install --no-cache-dir --no-deps -r requirements-jobspy.txt \
    && pip install --no-cache-dir -r requirements.txt

COPY job_radar ./job_radar
COPY config.yaml PROJECT.md README.md LICENSE THIRD_PARTY_NOTICES.md ./

RUN mkdir -p /app/data /app/resumes /app/data/backups /app/data/documents

CMD ["python", "-m", "job_radar.scheduler"]
