"""Replay manually labeled jobs against installed local Ollama models, one at a time."""

import argparse
import hashlib
import json
import os
import sqlite3
import statistics
import subprocess
import threading
import time
from dataclasses import replace
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from .articles import Article, ContentKind
from .config import load_config
from .ollama import ModelError, OllamaClient

MIB = 1024 ** 2
VRAM_LIMIT = 6144
LABELS = ("match", "reject", "mixed")


def export_jobs(database, path):
    with sqlite3.connect(Path(database).resolve().as_uri() + "?mode=ro", uri=True) as db:
        db.row_factory = sqlite3.Row
        rows = [dict(row, label=None) for row in db.execute("""
            SELECT title, source, url, content FROM articles
            WHERE content_kind='job_posting' AND content != '' ORDER BY rowid
        """)]
    if not rows:
        raise ValueError("No jobs with descriptions to label")
    with path.open("x", encoding="utf-8") as file:
        json.dump(rows, file, indent=2, ensure_ascii=False)


def dataset(path):
    rows = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(rows, list) or not rows:
        raise ValueError("Expected a nonempty JSON list of labeled jobs")
    seen = set()
    jobs = []
    for row in rows:
        if not isinstance(row, dict) or row.get("label") not in LABELS:
            raise ValueError("Each job needs a label of match, reject or mixed")
        if not all(isinstance(row.get(k), str) and row[k].strip() for k in ("url", "source", "content", "title")):
            raise ValueError("Missing job data")
        if row["url"] in seen:
            raise ValueError("Repeated URL in dataset")
        seen.add(row["url"])
        jobs.append((Article(row["url"], row["title"], row["source"], row["content"],
                             content_kind=ContentKind.JOB_POSTING), row["label"]))
    return jobs


def metrics(rows):
    definite = [r for r in rows if r["label"] != "mixed"]
    tp = sum(r["label"] == r["prediction"] == "match" for r in definite)
    good = sum(r["label"] == r["prediction"] for r in definite)
    matched = sum(r["prediction"] == "match" for r in definite)
    positives = sum(r["label"] == "match" for r in definite)
    return {
        "correct": good, "labeled": len(definite), "errors": sum(r["prediction"] == "error" for r in rows),
        "precision": tp / matched if matched else None, "recall": tp / positives if positives else None,
        "accuracy": good / len(definite) if definite else None,
        "median_seconds": statistics.median(r["seconds"] for r in rows),
        "seconds": sum(r["seconds"] for r in rows),
    }


def api(host, route, payload=None):
    data = json.dumps(payload).encode() if payload is not None else None
    with urlopen(Request(host + "/api/" + route, data=data,
                         headers={"Content-Type": "application/json"}), timeout=120) as response:
        return json.load(response)


def gpu_usage():
    line = subprocess.check_output(
        ["nvidia-smi", "-i", "0", "--query-gpu=memory.total,memory.used", "--format=csv,noheader,nounits"],
        text=True, timeout=5)
    total, used = map(int, line.split(","))
    return min(total, VRAM_LIMIT), used


def layer_budget(size, info, context, free_mib):
    """Estimate per-layer weights plus FP16 K/V cache. Reserve runtime and desktop space."""
    prefix = info.get("general.architecture", "")
    blocks = info.get(prefix + ".block_count")
    heads = info.get(prefix + ".attention.head_count_kv")
    width = info.get(prefix + ".attention.key_length")
    if not width and info.get(prefix + ".attention.head_count"):
        width = info.get(prefix + ".embedding_length", 0) // info[prefix + ".attention.head_count"]
    if not (blocks and heads and width and size):
        return 0
    kv = 2 * context * heads * (width + info.get(prefix + ".attention.value_length", width))
    available = max(0, free_mib - 1280) * MIB
    return min(blocks, int(available // (size / blocks + kv)))


def monitor(stop, usage):
    while not stop.wait(0.5):
        try:
            usage.append(gpu_usage()[1])
        except (OSError, ValueError, subprocess.SubprocessError):
            stop.set()


def run_model(config, model, jobs):
    host = config.ollama.base_url.rstrip("/")
    name = model if ":" in model else model + ":latest"
    record = next((r for r in api(host, "tags")["models"] if r["name"] == name), None)
    if not record:
        raise ValueError(f"{name} must be installed locally")
    if api(host, "ps")["models"]:
        raise RuntimeError("Wait for the local Ollama server to be idle before benchmarking")
    info = api(host, "show", {"model": name})["model_info"]
    limit, used = gpu_usage()
    layers = layer_budget(record["size"], info, config.ollama.context_tokens, limit - used)
    client = OllamaClient(replace(config.ollama, model=name, gpu_layers=layers), job_focus=config.job_focus)
    print(f"{name} with {layers} GPU layers, {used} MiB in use before loading", flush=True)
    rows = []
    stop = threading.Event()
    usage = [used]
    thread = threading.Thread(target=monitor, args=(stop, usage), daemon=True)
    thread.start()
    try:
        for index, (job, label) in enumerate(jobs, 1):
            started = time.monotonic()
            try:
                decision = client.evaluate(job, config.job_keywords)
                result = "reject" if decision.rejected else "match"
            except ModelError as error:
                print(f"Case {index} failed: {error}", flush=True)
                result = "error"
            elapsed = time.monotonic() - started
            usage.append(gpu_usage()[1])
            if stop.is_set() or max(usage) >= limit - 128:
                raise RuntimeError("VRAM pressure or lost GPU telemetry, stopping benchmark")
            print(f"{index}/{len(jobs)} expected {label}, got {result} in {elapsed:.1f}s, "
                  f"peak {max(usage)} MiB", flush=True)
            rows.append({"index": index, "label": label, "prediction": result, "seconds": elapsed})
    finally:
        stop.set()
        thread.join()
        api(host, "generate", {"model": name, "keep_alive": 0, "stream": False})
        for _ in range(60):
            if not api(host, "ps")["models"]:
                break
            time.sleep(0.5)
    return {"model": name, "digest": record["digest"], "gpu_layers": layers,
            "context": config.ollama.context_tokens, "peak_mib": max(usage),
            "cases": rows, **metrics(rows)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default="config.example.json")
    parser.add_argument("--dataset", type=Path, default=Path("benchmark.local.json"))
    parser.add_argument("--report", type=Path, default=Path("benchmark.local.results.json"))
    parser.add_argument("--host", help="Override the local Ollama URL")
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--export", metavar="DATABASE", help="Create a dataset from a read-only SQLite snapshot")
    action.add_argument("--models", nargs="+", help="Installed local model tags")
    args = parser.parse_args()
    os.umask(0o077)
    if args.export:
        export_jobs(args.export, args.dataset)
        return
    config = load_config(args.config)
    if args.host:
        config = replace(config, ollama=replace(config.ollama, base_url=args.host))
    if urlsplit(config.ollama.base_url).hostname not in ("localhost", "127.0.0.1", "::1"):
        parser.error("Use a local Ollama instance")
    if args.report.resolve() == args.dataset.resolve():
        parser.error("Report path must be different from dataset")
    jobs = dataset(args.dataset)
    report = {"dataset_sha256": hashlib.sha256(args.dataset.read_bytes()).hexdigest(), "models": []}
    for model in args.models:
        run = run_model(config, model, jobs)
        report["models"].append(run)
        args.report.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        print({k: v for k, v in run.items() if k != "cases"}, flush=True)


if __name__ == "__main__":
    main()
