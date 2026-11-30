import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    """Configuracao lida do ambiente, com defaults seguros para rodar local."""

    database_url: str = os.getenv("DATABASE_URL", "sqlite:///./docextract.db")
    secret_key: str = os.getenv("SECRET_KEY", "dev-secret-troque-em-producao")
    token_minutes: int = int(os.getenv("TOKEN_MINUTES", "120"))
    queue_mode: str = os.getenv("QUEUE_MODE", "inline")  # inline | thread | redis
    redis_url: str = os.getenv("REDIS_URL", "redis://localhost:6379/0")
    queue_name: str = os.getenv("QUEUE_NAME", "docextract:fila")
    max_upload_mb: int = int(os.getenv("MAX_UPLOAD_MB", "10"))
    rate_limit_per_minute: int = int(os.getenv("RATE_LIMIT_PER_MINUTE", "60"))

    # Armazenamento do arquivo original: permite baixar e reprocessar depois
    storage_mode: str = os.getenv("STORAGE_MODE", "disk")  # none | disk | s3
    storage_dir: str = os.getenv("STORAGE_DIR", "./storage")
    s3_bucket: str = os.getenv("S3_BUCKET", "docextract")
    s3_endpoint: str | None = os.getenv("S3_ENDPOINT")  # ex: http://minio:9000
    s3_region: str = os.getenv("S3_REGION", "us-east-1")

    # Webhooks
    webhook_timeout: int = int(os.getenv("WEBHOOK_TIMEOUT", "5"))
    webhook_retries: int = int(os.getenv("WEBHOOK_RETRIES", "3"))

    # Cobranca (modo teste por padrao; sem chamada externa)
    stripe_webhook_secret: str = os.getenv("STRIPE_WEBHOOK_SECRET", "whsec_teste_local")
    app_base_url: str = os.getenv("APP_BASE_URL", "http://localhost:8000")

    # Dono do produto: e-mails que entram como plano owner (sem teto nenhum).
    # Qualquer org criada por um deles vira owner automaticamente.
    owner_emails: str = os.getenv("OWNER_EMAILS", "theus.magm@gmail.com")
    # Token para conceder plano a mao (curl no /admin). Vazio desliga o endpoint.
    admin_token: str = os.getenv("ADMIN_TOKEN", "")

    # OCR: usado apenas quando o PDF nao tem camada de texto util
    ocr_ativo: bool = os.getenv("OCR_ATIVO", "1") not in ("0", "false", "False")
    ocr_dpi: int = int(os.getenv("OCR_DPI", "200"))
    ocr_max_paginas: int | None = int(os.getenv("OCR_MAX_PAGINAS", "0")) or None
    ocr_rotacao_auto: bool = os.getenv("OCR_ROTACAO_AUTO", "1") not in ("0", "false", "False")
    ocr_min_caracteres: int = int(os.getenv("OCR_MIN_CARACTERES", "40"))


settings = Settings()
