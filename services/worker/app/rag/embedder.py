"""Re-export shared swappable embedding providers for worker & eval compatibility."""

from opsbridge_shared.rag import (
    EmbeddingProvider,
    GeminiEmbeddingProvider,
    LocalHashEmbeddingProvider,
    OpenAIEmbeddingProvider,
    build_embedding_provider,
)

__all__ = [
    "EmbeddingProvider",
    "GeminiEmbeddingProvider",
    "LocalHashEmbeddingProvider",
    "OpenAIEmbeddingProvider",
    "build_embedding_provider",
]
