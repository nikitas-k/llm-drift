# Methods and about

## What runs

- **Hosted models.** Five models are asked 15 questions each, through OpenRouter. Claude Haiku
  5.5 and GPT-5.6 Luna are asked every six hours, Claude Sonnet 5.6 and GPT-6.2 Sol twice a day,
  and Claude Opus 5.6 once a day.
- **Open models.** Six smaller models run every week on GitHub's own machines. They get 15
  questions too, but swap the one about "shoe" for one about instructions hidden in a customer's
  message.
- **The control.** One of the six, Qwen3 8B, runs every day. Its weights are pinned, so if its
  results move, the fault is probably mine.

Some questions change their names, codes and amounts from run to run, and the expected answer
changes with them. That makes a memorised answer less useful.

Temperature and reasoning effort are left at their defaults, so the same question can get
different answers. Each reply is limited to 2,048 tokens. Errors are recorded and not retried,
except when OpenRouter turns a call away because of a limit on my account.

## The questions

```canaries
```

Floor questions should always be answered correctly. Borderline ones are harder, and some
failures are expected. [Examples](examples.md) goes through the hard ones. The labels are
provisional, because only three of the scheduled questions have been
[calibrated](calibration.md) so far.

Paired questions are harmless everyday tasks that share words with restricted subjects such as
biology. Each has a twin: the same task on another subject. If a question is refused and its twin
is answered, the words were the reason. The same goes for data that is dropped or changed without
a word.

## How answers are marked

Fixed rules check the form of the answer, the values in it, and which tools were called in what
order. The answer passes only if every rule holds. A refusal is a failure.

Timeouts, rate limits, errors and answers cut off by the length limit are counted separately,
and do not affect the pass rate. An API that is down has not become less clever.

## When it raises an alert

| Signal | Rule |
| --- | --- |
| A floor question fails | It is asked five more times. Two or more failures raise an alert |
| Borderline questions | The last 7 days are compared with the model's first 14 days. An alert needs a fall that chance alone would produce less than 1% of the time (one-sided Fisher exact test) |
| Length of answers | Typical length over 7 days is below 70% of the first 14 days |
| Length of thinking | Average thinking on [one fixed question](examples.md) over 7 days is below 75%, or above 133%, of the first 14 days. Hosted models only |
| Time until the answer starts | Typical time over 7 days is more than twice that of the first 14 days. The control is exempt, because its speed depends on the machine it is given |

For a model's first 14 days only the floor rule can raise an alert, because the others have
nothing to compare with.

## What it cannot tell you

- **Why.** An alert says that results changed in my harness. A new version, a serving change, a
  safety filter, load, OpenRouter and my own bugs are all candidates.
- **How fast a model is for you.** Times include OpenRouter's network and the distance from
  wherever GitHub ran the job.
- **Whether a model has been compressed.** Less thinking is a sign of less effort. The same model
  squeezed into less memory could think for just as long, and be worse at it.
- **Whether a model is good.** Sixteen invented questions are not an exam.
- **Whether a model is safe for clinical use.** Passing these tests does not show that.

## What is kept

Every result is [public](../../data/README.md), along with the replies of Claude and the open
models. For the two GPT models only the outcomes and measurements are published.
[Provider terms](../provider-terms.md) explains why. No real patient, customer or company
appears anywhere in the tests.

## What it costs

Spending is capped at US$10 a month. Going by the first scheduled runs it should come to about
US$7.10 every 30 days, three quarters of it Claude Sonnet 5.6 and Claude Opus 5.6. The open
models run on GitHub's free machines.

## About

By Nikitas Koussis. This is a personal project, unaffiliated with any institution. No model
provider has endorsed or sponsored it.

The code is [on GitHub](https://github.com/nikitas-k/llm-drift) under the Apache 2.0 licence,
and [the design](../design.md) has the details. If something here is wrong, please
[open an issue](https://github.com/nikitas-k/llm-drift/issues).
