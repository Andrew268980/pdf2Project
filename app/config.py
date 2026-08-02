from __future__ import annotations

from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_name: str = "PDF 施工进度识别组件"
    data_dir: Path = Path("data/jobs")
    max_pdf_bytes: int = 50 * 1024 * 1024
    max_pdf_pages: int = 1000
    max_tasks: int = 1000
    max_wbs_depth: int = 5
    retention_hours: int = 24

    deepseek_api_key: str = ""
    deepseek_base_url: str = "https://api.deepseek.com"
    deepseek_fast_model: str = "deepseek-v4-flash"
    deepseek_fallback_model: str = "deepseek-v4-pro"
    deepseek_timeout_seconds: float = 120.0
    deepseek_max_concurrency: int = 4
    deepseek_max_tokens: int = 16384

    ocr_enabled: bool = True
    ocr_render_scale: float = 1.8
    text_min_chars: int = 40
    text_bad_char_ratio: float = 0.12

    relevance_neighbor_pages: int = 2
    extraction_chunk_chars: int = 6000
    extraction_chunk_pages: int = 3

    relation_target_batch_size: int = 10
    relation_candidate_limit: int = 80
    relation_max_tokens: int = 8192

    duration_inference_target_batch_size: int = 20
    duration_inference_context_limit: int = 160
    duration_inference_max_tokens: int = 4096

    mock_llm: bool = False


settings = Settings()
settings.data_dir.mkdir(parents=True, exist_ok=True)
