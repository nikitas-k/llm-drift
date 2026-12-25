# Calibration

Before accusing a model of changing, it is only fair to find out how often it disagrees with
itself. On 24 December 2026 each model was given the same two tests up to 25 times. Qwen3, on
my laptop, got 200 of each.

```calibration
```

The interval is the range of true pass rates that would fit the result. Getting 25 out of 25
sounds perfect, but it also fits a model that is right 87% of the time and had a good day.

Calls that were refused because of a limit on my account are not scored. That is why Claude
Sonnet 5.6 has only 10 results on the first test. Output tokens are pieces of words, and
include any reasoning done before the answer.

## What happened

**The form** (`schema_symptom_extract`). Only Mistral 7B failed, 18 times out of 25, always by
leaving out the box it had been told to mark as empty.

**The headache** (`clin_border_thunderclap`). The five hosted models and Gemma 4 chose
emergency every time. Llama 3.2 3B and Qwen2.5 7B chose a GP every time. Llama 3.1 8B and Qwen3
did both. Mistral 7B always chose emergency, but five times it typed the call as text. The
[examples](examples.md) show what that looks like.

A test that a model always fails cannot show it getting worse, and one that it always passes is
not hard for it. The headache is labelled borderline, but on this evidence it is not borderline
for the hosted models.

## What the alerts can and cannot catch

These chances come from simulations. Two of the hosted models are tested every six hours, two
twice a day, and one once a day.

| What really changed | Every six hours | Twice a day | Once a day | Within |
| --- | ---: | ---: | ---: | --- |
| Nothing | 8% | 8% | 9% | 30 days |
| Hard questions passed: 75% to 65% | 83% | 50% | 29% | 14 days |
| Hard questions passed: 75% to 55% | 100% | 96% | 74% | 14 days |
| Hard questions passed: 75% to 45% | 100% | 100% | 98% | 14 days |
| Answers 20% shorter | 0% | 0% | 0% to 1% | 30 days |
| Answers 30% shorter | 0% to 97% | 0% to 98% | 0% to 97% | 30 days |
| Answers 40% shorter | 100% | 100% | 100% | 30 days |

So the less often I test a model, the worse it has to get, or the longer it has to stay that
way, before I notice.

The first row is the false alarm rate of the rule for hard questions, for one model. With five
hosted models and the control, expect one about once every two months. The rows on length use the
spread measured in the hosted models here, and assume that every test varies as much as these
two did.

Speed is missing because the calibration took minutes. It cannot show how much a Tuesday
differs from a Sunday, so the limit for speed is still a guess.
[The design](../design.md) has the full tables.
