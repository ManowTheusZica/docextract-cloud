FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

# OCR e' opcional: a imagem padrao fica leve (~120 MB). Para incluir o motor
# de OCR (RapidOCR + pymupdf + opencv-headless, ~+300 MB):
#   docker build --build-arg COM_OCR=1 -t docextract:ocr .
ARG COM_OCR=0

COPY requirements.txt requirements-ocr.txt ./
RUN pip install --no-cache-dir -r requirements.txt \
    && if [ "$COM_OCR" = "1" ]; then pip install --no-cache-dir -r requirements-ocr.txt; fi

COPY app ./app

EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
