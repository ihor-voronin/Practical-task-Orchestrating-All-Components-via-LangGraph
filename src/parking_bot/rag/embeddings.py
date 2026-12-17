"""Embedding model factory."""

from __future__ import annotations

from langchain_core.embeddings import DeterministicFakeEmbedding, Embeddings

from parking_bot.config import Settings

FASTEMBED_DEFAULT_MODEL = "BAAI/bge-small-en-v1.5"


class FastEmbedEmbeddings(Embeddings):
    """Local ONNX embeddings via fastembed, no API key needed."""

    def __init__(self, model_name: str = FASTEMBED_DEFAULT_MODEL) -> None:
        from fastembed import TextEmbedding

        self.model_name = model_name
        self._model = TextEmbedding(model_name=model_name)

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [vector.tolist() for vector in self._model.embed(texts)]

    def embed_query(self, text: str) -> list[float]:
        return next(iter(self._model.query_embed(text))).tolist()


def build_embeddings(settings: Settings) -> Embeddings:
    provider = settings.embedding_provider
    if provider == "openai":
        from langchain_openai import OpenAIEmbeddings

        if not settings.openai_api_key:
            raise RuntimeError(
                "OPENAI_API_KEY is not set. Add it to .env or switch to local embeddings "
                "with PARKING_EMBEDDING_PROVIDER=fastembed."
            )
        return OpenAIEmbeddings(
            model=settings.embedding_model,
            api_key=settings.openai_api_key,
            timeout=settings.model_timeout,
            max_retries=2,
        )
    if provider == "fastembed":
        model = settings.embedding_model
        if model.startswith("text-embedding"):  # still the OpenAI default
            model = FASTEMBED_DEFAULT_MODEL
        return FastEmbedEmbeddings(model)
    if provider == "fake":
        return DeterministicFakeEmbedding(size=64)
    raise ValueError(f"Unknown embedding provider: {provider!r}")
