# llm-drift

By Nikitas Koussis. This is a personal project, unaffiliated with any institution.

## What this is

A model behind an API can change without anyone mentioning it. `llm-drift` puts the same
small set of invented tests to several of them on a schedule, and notices when the answers,
or the time they take, begin to wander. The tests are called canaries, after the birds, who
were not consulted either. [The design](docs/design.md) explains how it works.

The patients, invoices and companies are all made up. Nothing here is clinical or financial
guidance. A model that passes has passed a software test, which does not show that it is
safe for clinical use.

## What this isn't

- **A leaderboard.** A handful of prompts cannot tell you which model is best. Each one
  is judged only against its own past, which is competition enough.
- **An explanation.** It can tell you that something changed. A new model version, a busy
  afternoon, a nervous safety filter and a bug of mine all look the same from here.
- **An accusation.** Models give different answers to the same question without any help
  from their makers. An anomaly is an anomaly in my harness until shown otherwise.
- **A status page.** It looks in every six hours at most. If an API is down, you will
  have heard.
- **A prophecy.** Results cover these prompts on these dates. They say nothing about your
  prompts, or about next Tuesday.
- **Affiliated with anyone.** No model provider has endorsed this, sponsored it or, as far
  as I know, noticed it.

## Baseline

![Calibration pass rates by model](docs/baseline.svg)

Before accusing a model of changing, it is only fair to find out how often it disagrees with
itself. Each one was given the same two tests up to 25 times. Qwen3, which lives on my laptop
and had no say in the matter, got 200 of each.

The first test copies a few facts into a form. Only Mistral 7B failed it, 18 times out of 25,
by leaving out the one box it had been told to mark as empty.

The second is a sudden, severe headache that has since eased, which should still go to
emergency. The three hosted models and Gemma 4 sent it there every time. Llama 3.2 3B and
Qwen2.5 7B sent it to a GP every time, which is at least consistent. Qwen3 chose emergency 93
times and a GP the other 107, with the same question and the same weights.

So one failed answer can mean very little, and the alert rules wait for several.
[Calibration](https://nikitas-k.github.io/llm-drift/calibration.html) has the numbers, and
[Examples](https://nikitas-k.github.io/llm-drift/examples.html) shows what right and wrong answers look like.

## Install

Python 3.11 or later, on macOS or Linux.

```sh
python -m venv .venv
. .venv/bin/activate
pip install -e '.[dev]'
```

## Run

No cost and no API keys, using a local model through Ollama:

```sh
ollama pull qwen3
drift validate
drift run -t qwen
drift report --local                  # writes local/site/index.html
drift report --local --format table   # results per canary, with 95% intervals
```

Records go to `local/`, which git ignores, and include the model's replies.

To measure how much results vary from run to run, repeat the two calibration canaries, or
name others with `-c`:

```sh
drift run -t qwen --repeats 25
```

Hosted models cost money and are skipped unless `--allow-paid` is given:

```sh
drift estimate
drift run -t haiku -c clin_redflag_chest --allow-paid
```

Hosted models are called through [OpenRouter](https://openrouter.ai), with one account and
one key. `OPENROUTER_API_KEY` is read from the environment. It never enters prompts or context.

`drift check` applies the alert rules and exits with code 1 if anything alerts. An alert
means that results changed in this harness. It does not show why.

## Private canaries

```sh
drift run -t qwen --pack-dir ./private_canaries
```

Records and replies from a private pack stay under `local/`. With a hosted target, the
prompts are sent to OpenRouter and the model's provider. Git also ignores
directories whose names start with `private`.

## Scheduled monitoring

The `monitor` workflow's schedule does nothing until it is switched on. Before doing so:

1. Read [Provider terms](docs/provider-terms.md). Live runs publish results and Claude's
   replies, even without the page.
2. Buy OpenRouter credit, create a key with a monthly limit of $9.20, and leave automatic
   top-up off. With a small balance, OpenRouter refuses calls made close together.
3. Add it as the repository secret `OPENROUTER_API_KEY`.
4. Set the repository variable `DRIFT_LIVE` to `true`.

Scheduled runs commit their records to `data/`. In a public repository anyone can read
them. They include a model's replies only if its target has `publish_replies: true`, which
GPT-5.6 does not. [data/README.md](data/README.md) says how the replies may be used.

To calibrate the hosted models, start the workflow by hand with a number of `repeats`. This
costs money and publishes its results, even if `DRIFT_LIVE` is off. Each one can spend at
most the manual share of the cap:

```sh
gh workflow run monitor.yml -f repeats=25
```

Add `-f model=sonnet` or `-f canary=schema_symptom_extract` to calibrate only one.

To publish the website as well, set Pages to deploy from GitHub Actions and set
`DRIFT_PUBLISH` to `true`. The `pages` workflow then rebuilds it after each run. The home page
takes its byline and "What this..." sections from this file, and the other pages are written
in [docs/pages](docs/pages). The figure above is a copy of the website's `baseline.svg`.

The monthly cap in [targets.yaml](targets.yaml) is split between scheduled runs and
manual runs. Each run reserves its highest possible cost before it starts and records
the actual cost when it ends. Manual runs on two machines do not see each other's spend.

## Open models

The `open-models` workflow runs the canaries on six open models, including one
prompt-injection test that hosted models do not get. Each model gets
its own GitHub runner, which is deleted afterwards. It uses no API keys, and standard
runners are free for public repositories.

Start it from the Actions tab, or set `DRIFT_OPEN_MODELS` to `true` to run all models
weekly and the control daily. It takes `repeats` too. The control is one model with pinned weights. If its
results move, the harness has changed.

## Test

```sh
pytest
ruff check .
```

## Licence

Apache-2.0
