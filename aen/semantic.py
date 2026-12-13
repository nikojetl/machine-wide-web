"""Optional in-process semantic scoring of bounded, public technical descriptions."""

from functools import lru_cache


def passage(p):
    return ". ".join(
        dict.fromkeys(
            s for s in [p.title, p.description, p.error, " ".join(p.keywords)] if s
        )
    )


class Encoder:
    def __init__(self):
        from .models import load

        self.tokenizer, self.session = load("encoder")
        self.tokenizer.enable_truncation(max_length=192)
        self.document = lru_cache(maxsize=256)(self.embed)

    def embed(self, text):
        import numpy as np

        item = self.tokenizer.encode(text)
        ids = np.asarray([item.ids], dtype=np.int64)
        mask = np.asarray([item.attention_mask], dtype=np.int64)
        values = self.session.run(
            ["last_hidden_state"],
            dict(input_ids=ids, attention_mask=mask, token_type_ids=np.zeros_like(ids)),
        )[0]
        pooled = (values[0] * mask[0, :, None]).sum(axis=0)
        norm = np.linalg.norm(pooled)
        if not np.isfinite(norm) or norm <= 0:
            raise ValueError("Invalid local embedding")
        return pooled / norm

    def score(self, query, problem):
        return float(query @ self.document(passage(problem)))


def hybrid_support(lexical, similarity, title_hits, query, error):
    from .retrieval import signature, words

    # A sentence can mention only the topic. Require independent support
    # for a semantic rescue, and allow literal one-word navigation.
    if lexical:
        return True
    if len(query.split()) < 3:
        return False
    error_hits = set(words(signature(error or ""))) & set(words(signature(query)))
    return similarity >= 0.68 or (
        similarity >= 0.56 and (title_hits >= 2 or len(error_hits) >= 2)
    )
