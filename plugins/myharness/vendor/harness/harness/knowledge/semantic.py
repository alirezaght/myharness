"""Optional pinned local sentence embeddings; no network or automatic provisioning."""

import math
import os
from dataclasses import asdict, dataclass
from pathlib import Path

from harness.knowledge.models import canonical, digest

MODEL_SHA256 = "6fd5d72fe4589f189f8ebc006442dbb529bb7ce38f8082112682524616046452"
TOKENIZER_SHA256 = "be50c3628f2bf5bb5e3a7f17b1f74611b2561a3a27eeab05e5aa30f411572037"


class SemanticUnavailable(Exception):
    """A bounded public reason, never arbitrary inference exception text."""


@dataclass(frozen=True)
class ModelIdentity:
    model: str = "sentence-transformers/all-MiniLM-L6-v2"
    revision: str = "1110a243fdf4706b3f48f1d95db1a4f5529b4d41"
    model_sha256: str = MODEL_SHA256
    tokenizer_sha256: str = TOKENIZER_SHA256
    runtime: str = ""
    tokenizer_runtime: str = ""
    pooling: str = "masked-mean-l2-v1-sequence256"
    dimension: int = 384

    @property
    def key(self):
        return digest(canonical(asdict(self)).encode())


def validate_vectors(vectors, count, dimension):
    if len(vectors) != count:
        raise SemanticUnavailable("invalid-model-output")
    result = []
    for vector in vectors:
        if len(vector) != dimension or not all(math.isfinite(float(x)) for x in vector):
            raise SemanticUnavailable("invalid-model-output")
        norm = math.sqrt(sum(float(x) ** 2 for x in vector))
        if norm <= 1e-12:
            raise SemanticUnavailable("invalid-model-output")
        result.append(tuple(float(x) / norm for x in vector))
    return tuple(result)


class LocalOnnxEmbedder:
    def __init__(self, directory):
        try:
            import onnxruntime as ort

            disable_telemetry = getattr(ort, "disable_telemetry_events", None)
            if disable_telemetry is not None:
                disable_telemetry()
            import tokenizers
            from tokenizers import Tokenizer

            directory = Path(directory)
            model = (directory / "model.onnx").read_bytes()
            tokenizer = (directory / "tokenizer.json").read_bytes()
            if digest(model) != MODEL_SHA256 or digest(tokenizer) != TOKENIZER_SHA256:
                raise SemanticUnavailable("model-integrity-mismatch")
            options = ort.SessionOptions()
            options.intra_op_num_threads = 1
            options.inter_op_num_threads = 1
            self.session = ort.InferenceSession(
                model, sess_options=options, providers=["CPUExecutionProvider"]
            )
            self.tokenizer = Tokenizer.from_str(tokenizer.decode())
            self.tokenizer.enable_truncation(max_length=256)
            self.tokenizer.enable_padding()
            self.identity = ModelIdentity(
                runtime=ort.__version__, tokenizer_runtime=tokenizers.__version__
            )
        except SemanticUnavailable:
            raise
        except Exception as error:
            raise SemanticUnavailable("model-unavailable") from error

    def embed(self, texts):
        try:
            import numpy as np

            if not 1 <= len(texts) <= 16 or any(len(text.encode()) > 8192 for text in texts):
                raise SemanticUnavailable("model-input-budget")
            encoded = self.tokenizer.encode_batch(list(texts))
            inputs = {
                "input_ids": np.array([e.ids for e in encoded], dtype=np.int64),
                "attention_mask": np.array([e.attention_mask for e in encoded], dtype=np.int64),
                "token_type_ids": np.array([e.type_ids for e in encoded], dtype=np.int64),
            }
            inputs = {i.name: inputs[i.name] for i in self.session.get_inputs()}
            output = self.session.run(None, inputs)[0]
            mask = inputs["attention_mask"][..., None]
            pooled = (output * mask).sum(axis=1) / mask.sum(axis=1).clip(min=1)
            return validate_vectors(pooled, len(texts), self.identity.dimension)
        except SemanticUnavailable:
            raise
        except Exception as error:
            raise SemanticUnavailable("model-inference-failed") from error


def resolve_embedder():
    directory = os.environ.get("HARNESS_KNOWLEDGE_MODEL")
    return LocalOnnxEmbedder(directory) if directory else None
