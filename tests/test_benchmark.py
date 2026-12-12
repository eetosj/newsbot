import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from newsbot.articles import Article, ContentKind
from newsbot.benchmark import MIB, dataset, export_jobs, layer_budget, metrics, run_model
from newsbot.config import load_config
from newsbot.ollama import EvaluationDecision
from newsbot.storage import ArticleStore


class BenchmarkTests(unittest.TestCase):
    def test_only_read_jobs_and_do_not_guess_labels(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "articles.sqlite3"
            path = Path(directory) / "cases.json"
            with ArticleStore(database) as store:
                store.add(Article("news", "News", "Press", "Story"))
                store.add(Article("job", "Firmware intern", "Example", "Test drivers.",
                                  content_kind=ContentKind.JOB_POSTING))
            export_jobs(database, path)
            with self.assertRaises(FileExistsError):
                export_jobs(database, path)
            rows = json.loads(path.read_text())
            self.assertEqual(len(rows), 1)
            with self.assertRaises(ValueError):
                dataset(path)
            rows[0]["label"] = "match"
            path.write_text(json.dumps(rows))
            job, label = dataset(path)[0]
            self.assertEqual((job.title, label), ("Firmware intern", "match"))
            path.write_text(json.dumps(rows * 2))
            with self.assertRaises(ValueError):
                dataset(path)

    def test_failures_count_against_accuracy_and_mixed_roles_are_unscored(self):
        rows = [{"label": a, "prediction": b, "seconds": 1} for a, b in
                [("match", "match"), ("match", "error"), ("reject", "match"),
                 ("reject", "reject"), ("mixed", "match")]]
        values = metrics(rows)
        self.assertEqual((values["correct"], values["labeled"], values["errors"]), (2, 4, 1))
        self.assertEqual(values["precision"], 0.5)
        self.assertEqual(values["recall"], 0.5)
        self.assertEqual(values["accuracy"], 0.5)

    def test_layer_budget_reserves_headroom_and_context_memory(self):
        info = {"general.architecture": "qwen3", "qwen3.block_count": 36,
                "qwen3.attention.head_count_kv": 8, "qwen3.attention.key_length": 128}
        size = 5000 * MIB
        count = layer_budget(size, info, 16384, 5000)
        self.assertTrue(0 < count < 36)
        self.assertLess(count, layer_budget(size, info, 4096, 5000))
        self.assertEqual(layer_budget(size, {}, 4096, 5000), 0)
        self.assertEqual(layer_budget(size, info, 4096, 512), 0)

    def test_unload_on_pressure_and_no_training_or_sending(self):
        config = load_config("config.example.json")
        job = Article("job", "Trainee", "Example", "Write firmware", content_kind=ContentKind.JOB_POSTING)
        tag = {"name": "local:latest", "size": MIB, "digest": "abc"}
        with patch("newsbot.benchmark.api", side_effect=[{"models": [tag]}, {"models": []},
                   {"model_info": {}}, {}, {"models": []}]) as api, \
                patch("newsbot.benchmark.monitor"), \
                patch("newsbot.benchmark.gpu_usage", side_effect=[(6144, 1000), (6144, 6050)]), \
                patch("newsbot.benchmark.OllamaClient") as client:
            client.return_value.evaluate.return_value = EvaluationDecision(True, "Test", None)
            with self.assertRaisesRegex(RuntimeError, "VRAM"):
                run_model(config, "local", [(job, "reject")])
            self.assertEqual(api.call_args_list[-2].args[2]["keep_alive"], 0)
            client.return_value.evaluate.assert_called_once_with(job, config.job_keywords)
