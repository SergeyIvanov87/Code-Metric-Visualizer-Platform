#!/usr/bin/env python

#from langchain_huggingface import HuggingFaceEmbeddings
from fastembed import TextEmbedding

'''def get_embedding_model():
    # the main limitation is important: text beyond 256 word pieces is truncated. It is intended for sentences and short
    model_name = "sentence-transformers/all-MiniLM-L6-v2"
    embedding_model = HuggingFaceEmbeddings(
        model_name=model_name,
        model_kwargs={
            "device": "cpu",
        },
        encode_kwargs={
            "normalize_embeddings": True,
            "batch_size": 16,
        },
    )
    return embedding_model
'''

#!/usr/bin/env python

from abc import ABC, abstractmethod
from collections.abc import Iterable

from fastembed import TextEmbedding


Embedding = list[float]


class EmbeddingModelWrapper(ABC):
    @abstractmethod
    def embed_documents(
        self,
        texts: Iterable[str],
    ) -> list[Embedding]:
        pass

    @abstractmethod
    def embed_query(self, text: str) -> Embedding:
        pass


class FastEmbedModel(EmbeddingModelWrapper):
    def __init__(self, raw_model: TextEmbedding) -> None:
        self.model_handle = raw_model

    def embed_documents(
        self,
        texts: Iterable[str],
    ) -> list[Embedding]:
        return [
            vector.tolist()
            for vector in self.model_handle.passage_embed(texts)
        ]

    def embed_query(self, text: str) -> Embedding:
        embeddings = self.model_handle.query_embed(text)
        return next(iter(embeddings)).tolist()


def get_embedding_model() -> EmbeddingModelWrapper:
    raw_model = TextEmbedding(
        model_name="BAAI/bge-small-en-v1.5",
    )
    return FastEmbedModel(raw_model)
