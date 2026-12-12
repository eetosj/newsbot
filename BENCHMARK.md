# Comparing local job classifiers

The benchmark replays the same job titles and descriptions through the bot's
structured relevance and summary request. It checks the response format and
the supporting duty quote. It bypasses title exclusions so that obvious
technician jobs also test the model. There is no collection, feedback, summary
revision or Discord delivery during the comparison.

## Prepare a dataset

Use a database containing real candidates. To include negative examples that
the current collector filters out, use an earlier snapshot.

```sh
.venv/bin/python -m newsbot.benchmark --export newsbot.sqlite3
```

This opens SQLite read-only and creates `benchmark.local.json`. Export refuses
to overwrite an existing dataset. Edit each `label` before running a comparison.

| Label | Meaning |
| --- | --- |
| `match` | A qualifying junior or internship role with specific technical duties |
| `reject` | Physical installation, maintenance, business duties or another clear mismatch |
| `mixed` | Some tracks or duties qualify and others do not |

Keep ambiguous cases visible when reviewing the results. Only the two clear
labels count toward accuracy, precision and recall. A failed request or an
invalid duty quote counts against accuracy on a clear case. The model sees
only job data. The labels stay with the evaluator. Dataset files and reports
named `benchmark.local*.json` are ignored by Git.

## Run on a 6 GB GPU

Use local Ollama and an NVIDIA GPU with `nvidia-smi`. Close other GPU-heavy
applications first. The runner requires an idle Ollama server and an already
installed model. It uses the model size, architecture, key/value cache and
context length to estimate the layer count for GPU offloading. It leaves
1,280 MiB of headroom after subtracting current GPU usage from the smaller
of 6,144 MiB and the physical memory size. Missing model metadata defaults
to CPU execution. The remaining layers run in system RAM.

The runner samples total memory use on GPU 0 roughly twice per second. It
stops before the next case if telemetry fails or the sampled peak gets within
128 MiB of the limit. Sampling can miss short spikes. It does not impose a
hardware quota. Models run sequentially, with an explicit unload between
runs. Each report records model digests, the dataset hash, context length,
GPU layers, peak memory, timing and individual predictions. Median times
include the first cold request and exclude unloading.

```sh
.venv/bin/python -m newsbot.benchmark --models qwen3-instruct-local \
    --report benchmark.local.4b.json
```

To compare additional installed models, list their tags after `--models`.
The local comparison in this checkout uses a separate Ollama cache for
the larger models. Its contents can be served in another terminal with

```sh
OLLAMA_HOST=127.0.0.1:11578 OLLAMA_MODELS="$HOME/.cache/newsbot-benchmark" \
    OLLAMA_MAX_LOADED_MODELS=1 OLLAMA_NUM_PARALLEL=1 OLLAMA_NO_CLOUD=1 ollama serve
```

Run the following command while the main service is idle.

```sh
.venv/bin/python -m newsbot.benchmark --host http://127.0.0.1:11578 \
    --models qwen3:8b qwen2.5:7b --report benchmark.local.larger.json
```

## Finland job sample

The December 12, 2026 sample has 15 actual vacancies from employer boards,
Valtiolle, LinkedIn and Duunitori. Six clear matches cover web and software
development, software testing, technical architecture and data science.
Seven clear rejections cover physical operations, procurement, project
documentation, product management, product design, accounting and legal
work. The business engineering role and a program with multiple placement
tracks are marked mixed. These are working labels based on the stated
preferences, without independent review. This small sample helped shape the
prompt, so it cannot estimate accuracy on unseen job listings.

### Results on the GTX 1660 SUPER

Each model used a 16,384-token context with thinking disabled and
temperature zero. The same 15 inputs ran in the same order. Errors count
across all 15, including mixed cases. The correct column covers the 13
clear labels only. The peak includes the desktop and other GPU activity.

| Model | GPU layers | Correct | Errors | Median per job | Peak GPU use |
| --- | ---: | ---: | ---: | ---: | ---: |
| Qwen3 4B Instruct Q4_K_M (`cdf10edcef7c`) | 33 | 11/13 | 1 | 10.1 s | 5,149 MiB |
| [Qwen3 8B](https://ollama.com/library/qwen3:8b) Q4_K_M (`500a1f067a9f`) | 21 | 9/13 | 4 | 22.8 s | 5,002 MiB |
| [Qwen2.5 7B](https://ollama.com/library/qwen2.5:7b) Q4_K_M (`845dbda0ea48`) | 22 | 6/13 | 5 | 16.7 s | 4,823 MiB |

Keep the current 4B model for this machine. It returned the most valid
correct decisions and had the shortest median time. It missed one duty
quotation and accepted a product management internship. The 8B model found
all six clear matches, but accepted a project documentation role and often
returned a summary alongside a rejection. The 7B model found two of the six
clear matches. Its errors also came from rejection summaries. The pipeline
keeps invalid replies pending and requires a successful reevaluation.

| Role category | Label | 4B | 8B | 7B |
| --- | --- | --- | --- | --- |
| Web development | match | match | match | reject |
| Junior application development | match | match | match | match |
| Testing and systems architecture | match | match | match | error |
| Public procurement | reject | reject | error | reject |
| ICT project documentation | reject | reject | match | reject |
| Software testing | match | error | match | error |
| Data science | match | match | match | reject |
| Software engineering | match | match | match | match |
| Business engineering | mixed | match | error | reject |
| Product management | reject | match | reject | reject |
| Multiple mission tracks | mixed | match | match | reject |
| Product design | reject | reject | error | reject |
| Data center technician | reject | reject | reject | error |
| Revenue and accounting operations | reject | reject | reject | error |
| Legal | reject | reject | error | error |

The local dataset has SHA-256 digest
`f2a442542fc54aabb5f339f1f1f30d6c003aa824f8d215204c1da7ddd9b01fbe`.
The input text and the three per-case timing reports remain in
`benchmark.local*.json` on this machine. Results can vary with offloading,
prompt order, context and runtime versions, even at temperature zero.
