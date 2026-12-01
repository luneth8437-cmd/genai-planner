import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import local_retrieval as search


class RetrievalTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.library = self.root / search.IMPORT_DIR
        self.library.mkdir()

    def test_keyword_updates_only_changed_and_removes_deleted_documents(self):
        path = self.library / "课程.md"
        path.write_text("条件概率与贝叶斯公式。", encoding="utf-8")
        self.assertFalse(search.search(self.root, "贝叶斯")["ready"])
        self.assertFalse((self.root / search.INDEX).exists())
        self.assertEqual(search.rebuild(self.root, self.root)["indexed"], 1)
        self.assertEqual(search.search(self.root, "贝叶斯")["results"][0]["file"], path.name)
        self.assertEqual(search.rebuild(self.root, self.root)["unchanged"], 1)
        path.write_text("矩阵分解和线性代数。", encoding="utf-8")
        self.assertEqual(search.rebuild(self.root, self.root)["indexed"], 1)
        self.assertEqual(search.search(self.root, "贝叶斯")["results"], [])
        self.assertEqual(search.search(self.root, "矩阵分解")["results"][0]["file"], path.name)
        path.unlink()
        search.rebuild(self.root, self.root)
        self.assertEqual(search.search(self.root, "矩阵分解")["results"], [])

    def test_vector_and_hybrid_with_fixed_offline_vectors(self):
        (self.library / "regression.txt").write_text("Multicollinearity inflates the variance of regression coefficients.")
        (self.library / "other.txt").write_text("Gate assignments determine the departure terminal.")

        def encode(texts, prefix):
            return [[1.0, 0.0] if ("Multicollinearity" in t or "多重共线性" in t) else [0.0, 1.0] for t in texts]

        with patch.object(search.local_embeddings, "configured_model", return_value=("example", encode)):
            search.rebuild(self.root, self.root, semantic=True)
            self.assertEqual(search.search(self.root, "多重共线性", mode="semantic")["results"][0]["file"],
                             "regression.txt")
            self.assertEqual(search.search(self.root, "多重共线性 Multicollinearity", mode="hybrid")["results"][0]["file"],
                             "regression.txt")
        with patch.object(search.local_embeddings, "configured_model", return_value=("new", encode)):
            self.assertFalse(search.search(self.root, "多重共线性", mode="semantic")["semantic_indexed"])

    def test_keyword_refresh_keeps_valid_semantic_vectors(self):
        path = self.library / "notes.txt"
        path.write_text("Truth tables show the truth value of a proposition.", encoding="utf-8")

        def encode(texts, prefix):
            return [[1.0, 0.0] for _ in texts]

        with patch.object(search.local_embeddings, "configured_model", return_value=("example", encode)):
            search.rebuild(self.root, self.root, semantic=True)
            original = search.search(self.root, "truth tables", mode="semantic")
            self.assertTrue(original["semantic_indexed"])
            # The keyword refresh works without the model and preserves the unchanged vectors.
            with patch.object(search.local_embeddings, "configured_model", return_value=None):
                self.assertEqual(search.rebuild(self.root, self.root)["unchanged"], 1)
            self.assertEqual(search.search(self.root, "truth tables", mode="semantic"), original)

            path.write_text("Matrix factorization decomposes a matrix into a product.", encoding="utf-8")
            self.assertEqual(search.rebuild(self.root, self.root)["indexed"], 1)
            self.assertFalse(search.search(self.root, "truth tables", mode="semantic")["semantic_indexed"])
            self.assertEqual(search.search(self.root, "Matrix factorization")["results"][0]["file"], path.name)
            search.rebuild(self.root, self.root, semantic=True)
            self.assertTrue(search.search(self.root, "Matrix factorization", mode="semantic")["semantic_indexed"])

    @unittest.skipUnless(os.environ.get("TUM_RETRIEVAL_MODEL"), "optional local E5 files")
    def test_real_model_multilingual_smoke(self):
        (self.library / "regression.txt").write_text("Multicollinearity occurs when explanatory variables in a regression "
                                                     "are highly correlated, inflating the variance of their coefficients.")
        (self.library / "travel.txt").write_text("The ferry timetable has ten departures every weekday.")
        (self.library / "math.txt").write_text("A quadratic equation can have two distinct real roots.")
        search.rebuild(self.root, self.root, semantic=True)
        for mode in ("keyword", "semantic", "hybrid"):
            start = time.perf_counter()
            hits = search.search(self.root, "回归中的多重共线性会有什么后果？", mode=mode)["results"]
            elapsed = (time.perf_counter() - start) * 1000
            recall = int(any(r["file"] == "regression.txt" for r in hits))
            print(f"{mode}: Recall@5={recall}, latency={elapsed:.1f} ms (one fictional query)")
            if mode != "keyword":
                self.assertEqual(hits[0]["file"], "regression.txt")


if __name__ == "__main__":
    unittest.main()
