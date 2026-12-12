# Non-thinking model setup

The researched candidate was `qwen3:4b-instruct-2507-q4_K_M`.
The learner installed the non-thinking GGUF under the local tag
`qwen3-instruct-local:latest`; the bot now uses `qwen3-instruct-local` by default.

- [Qwen's model card](https://huggingface.co/Qwen/Qwen3-4B-Instruct-2507)
  explicitly identifies this version as non-thinking only.
- [Ollama's model entry](https://ollama.com/library/qwen3:4b-instruct-2507-q4_K_M)
  lists 4B parameters, Q4_K_M quantization, and about 2.5 GB of model weights.
- Finnish and English relevance/summary quality still need evaluation on actual
  collected items. The size of weights is not the complete GPU memory requirement.

Both `qwen3-local:latest` and `qwen3-instruct-local:latest` are installed. The
learner performed the installation. The agent's stalled download request was
cancelled after installation, and the original model remains available.

## Verification results

- Metadata identifies `qwen3-4b-instruct.gguf`, 4B parameters, Q4_K_M quantization.
  Its imported capability/template metadata still contains thinking indicators,
  so runtime output was checked rather than relying on those labels alone.
- Tiny JSON probe: `{"ready": true}`, `finish=stop`, six generated tokens,
  zero thinking characters.
- Previously failing Finnish article: valid decision and summary, `finish=stop`,
  277 generated tokens, 20.5 seconds.
- English paper abstract: valid decision and preview, `finish=stop`,
  190 generated tokens, 7.7 seconds.
- Both article samples entered ready state in a temporary database with zero
  evaluation errors. The learner's default article queue was not changed by testing.
- `config.example.json` now selects the local instruct tag and retains `think: false`.

Evaluate a small batch with the configured default:

```sh
.venv/bin/python -m newsbot --evaluate --limit-items 3
```

This evaluates the default database. No Discord or Telegram messages are sent by
evaluation. These two samples establish functional operation; broader relevance
and summary quality still need review.

## Job evaluation check

On 2026-12-12, a temporary queue held three Finnish Valtiolle candidates.
With the example job groups, `qwen3-instruct-local` accepted two technical
internship postings and rejected a procurement internship in an IT department.
Both accepted summaries passed the model's source check and appeared in the
local preview. No Discord messages were sent.

Review the previews before sending. The model produced awkward Finnish and
presented a possible assignment as a definite duty. The same model checking
its drafts can miss these errors. The sender takes the original link and any
structured application deadline directly from stored feed data.

The expanded collection trial on the same day produced 13 candidates. The
model sometimes treated alternative technical skills as separate requirements.
When the title contains a specific match for every group, the prompt shows
the matched alternatives. If a group matches only a very short term such as
“IT”, the focused search also looks for matches in the description. In
targeted retests, the model accepted an entry-level data scientist and
rejected a procurement internship in an IT department.

A follow-up check of three jobs exposed two risks.
A draft gave a fixed weekly schedule where the source gave an estimate.
Another draft for a Verda vacancy mentioned the company's headquarters as a
work location. The prompt now asks the model to preserve estimates and use
the actual workplace. Review these details in the preview even when the
verification pass succeeds. For imported listings, the verifier sees the
supplied facts and cannot check them against the external page.

## Checking job preferences

The original search accepted a junior data center technician because the
title matched both groups and the prompt encouraged hardware operations.
The [current search](README.md#what-counts-as-a-technical-job) separates
hardware-related software work from equipment installation and maintenance.
Whole title phrases catch obvious exclusions before inference. For other
jobs the model receives the user's description of the work they want and
must identify a primary duty in the posting. Python checks the text of the
quote. The model still judges whether it describes relevant work.

Run the optional local model check after changing the model or preferences.
It uses the example config, six short English and Finnish scenarios and no
Discord connection. All six scenarios reach the model, including the two
physical jobs with ambiguous titles.

```sh
NEWSBOT_TEST_OLLAMA=1 .venv/bin/python -m unittest discover -s tests -p test_job_focus.py -v
```

In the 2026-12-12 check, the local model accepted driver development,
embedded programming, data center automation and manual software QA.
It rejected server installation and equipment servicing. It also rejected
the original Verda listing in a separate check that bypassed the title
filter. These examples exercise specific failure cases. They cannot
estimate accuracy across all future listings.

The same day, a replay of 15 real candidates in a temporary database
accepted eight jobs and rejected seven. The original filter had accepted
ten. The updated filter dropped the technician job, an ICT project
documentation internship and a product management internship. It added a
business engineering role with data analytics and automation duties.
One accepted program offered software QA alongside nontechnical placements.
Review the individual tracks in that kind of listing. No replay messages
were sent to Discord.
