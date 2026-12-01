"""Optional CPU inference for a locally provisioned multilingual E5 ONNX model."""
import hashlib
import os
from functools import lru_cache
from pathlib import Path


class EmbeddingError(ValueError):
    pass


@lru_cache(maxsize=1)
def _load(model_path, tokenizer_path, signature):
    try:
        import numpy as np
        import onnxruntime as ort
        from tokenizers import Tokenizer
    except ImportError as exc:
        raise EmbeddingError("语义检索需要在项目环境安装 numpy、onnxruntime 和 tokenizers。") from exc
    try:
        session = ort.InferenceSession(str(model_path), providers=["CPUExecutionProvider"])
        tokenizer = Tokenizer.from_file(str(tokenizer_path))
        tokenizer.enable_truncation(max_length=512)
        tokenizer.enable_padding()
    except Exception as exc:
        raise EmbeddingError("无法加载指定的本地 E5 ONNX 模型。") from exc
    inputs = {x.name for x in session.get_inputs()}
    if not {"input_ids", "attention_mask"} <= inputs or "last_hidden_state" not in {
        x.name for x in session.get_outputs()
    }:
        raise EmbeddingError("需要输出 last_hidden_state 的 E5 ONNX 模型。")

    def encode(texts, prefix):
        batch = tokenizer.encode_batch([prefix + text for text in texts])
        arrays = {
            "input_ids": np.asarray([x.ids for x in batch], dtype=np.int64),
            "attention_mask": np.asarray([x.attention_mask for x in batch], dtype=np.int64),
            "token_type_ids": np.asarray([x.type_ids for x in batch], dtype=np.int64),
        }
        try:
            states, = session.run(["last_hidden_state"], {k: v for k, v in arrays.items() if k in inputs})
            mask = arrays["attention_mask"][:, :, None]
            pooled = (states * mask).sum(axis=1) / mask.sum(axis=1)
            norm = np.linalg.norm(pooled, axis=1, keepdims=True)
            if (norm <= 0).any() or not np.isfinite(norm).all():
                raise ValueError("invalid vector")
            return (pooled / norm).tolist()
        except Exception as exc:
            raise EmbeddingError("本机模型无法生成检索向量。") from exc

    key = hashlib.sha256(repr(signature).encode()).hexdigest()
    return key, encode


def configured_model():
    folder = os.environ.get("TUM_RETRIEVAL_MODEL")
    if not folder:
        return None
    directory = Path(folder).expanduser().resolve()
    files = (directory / "model.onnx", directory / "tokenizer.json")
    try:
        signature = tuple((str(p), p.stat().st_size, p.stat().st_mtime_ns) for p in files)
    except OSError as exc:
        raise EmbeddingError("本机模型目录需要 model.onnx 和 tokenizer.json。") from exc
    return _load(*files, signature)
