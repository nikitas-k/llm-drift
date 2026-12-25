# Provider terms

Read on 24 December 2026 from each provider's own pages, listed under [Sources](#sources).
This is a reading of the terms for this project, not legal advice. Terms change, so read
them again before publishing anything and whenever a provider announces an update.

## Summary

| Question | Anthropic | OpenAI |
| --- | --- | --- |
| May the models be benchmarked? | Nothing found that bars it | Yes. The usage policies allow "model evaluation and benchmarking" |
| May results be published? | Nothing found that bars it | Research publications are welcomed |
| May replies be published? | The customer owns them | The customer owns them, but each should be reviewed by hand before sharing |
| May the models be named on a public page? | Yes, factually. Its guidelines ask for approval, but they are not part of the contract | Yes. Its brand guidelines say to use the model's proper name. The company's name or logo on a website needs written permission |
| May replies train another model? | No, without authorisation | No, if the model is a substitute for OpenAI's |
| Is the service offered in Australia? | Yes | Yes |

Hosted models are called through OpenRouter. Its terms apply as well as the ones above.

The open models' licences allow this use. GitHub and Ollama each have one clause that could
be read either way.

## Settled

1. **OpenAI replies.** The monitor publishes replies without anyone reading them, and
   OpenAI's sharing policy says to review each one first. Only outcomes and measurements
   are published for `gpt5` and `gpt6`.
2. **`ent_ticket_injection`.** It runs only on the open models and local Qwen3.
3. **Notice beside the data.** The repository's Apache-2.0 licence would otherwise appear
   to cover the replies. [data/README.md](../data/README.md) sets out what they are and
   how they may be used.
4. **Independence.** The page says that the project is independent and is not affiliated
   with or endorsed by any model provider.
5. **Naming the models.** The page names models, not companies, and uses no logos. This
   needs no permission as long as it stays factual. Ask first before using a logo, putting
   "OpenAI" on the page, or issuing a press release. See [Naming](#naming).
6. **GitHub runners.** The open models run weekly without asking GitHub first. If GitHub
   objects, the runs stop.

## Naming

- **Trade mark law:** Australia's Trade Marks Act 1995, section 122, allows a sign to be
  used in good faith to describe goods or services, and a trade mark to be used in
  comparative advertising. Other countries have their own rules.
- **Anthropic:** the Commercial Terms do not restrict naming Anthropic or Claude, and do
  not incorporate the Trademark Guidelines. The guidelines say its trademarks may be used
  "only in materials we approve beforehand", which is its stated position and not a term of
  the contract. They also rule out implying a relationship.
- **OpenAI:** section 10 of the Services Agreement is a contract term, so a disclaimer does
  not remove it. It covers "the other Party's name or logo", and the page shows only a
  model name. The brand guidelines say to use the correct model name, to keep references
  factual, and to state that the work is independent. This repository's documents do name
  OpenAI, in factual descriptions of the kind those guidelines allow.

## Anthropic

| Topic | Term | Effect here |
| --- | --- | --- |
| Outputs | Commercial Terms, B: the customer owns outputs | Replies may be stored and published |
| Competing use | D.4: no building a competing product, training competing models or reverse engineering | Measuring behaviour does none of these |
| Benchmarking | No clause found in the Commercial Terms, Service Specific Terms or Usage Policy | Not barred |
| Accuracy | D.3: users must be told that outputs may be wrong | Covered by the notice beside the data |
| Naming | Trademark Guidelines: use "only in materials we approve beforehand", with no implied affiliation and no harm to reputation | Not part of the contract. See [Naming](#naming) |
| Prompt injection | Usage Policy: no bypassing guardrails "by instructing the model to produce harmful outputs (e.g., jailbreaking or prompt injection)" without authorisation | `ent_ticket_injection` is not sent to Claude |
| Medical and financial advice | Usage Policy: a qualified person must review advice before an individual relies on it | The patients and companies are invented, and nobody receives the replies as advice |
| Enforcement | Usage Policy: suspected violations may lead to throttled or limited access | A flagged canary could itself change the results |

## OpenAI

| Topic | Term | Effect here |
| --- | --- | --- |
| Outputs | Services Agreement, 4.1: the customer owns outputs | Replies may be stored |
| Benchmarking | Usage Policies: evaluation and benchmarking are allowed, within the limits on training | Allowed |
| Training | Services Agreement, 3.3(e), and Usage Policies: outputs may not help train substitute models, including outputs from evaluations supplied later | GPT replies are not published, and the notice beside the data covers the rest |
| Publicity | Services Agreement, 10: no use of the other party's "name or logo on their websites, media, or marketing materials", and no public statement about the relationship, without written permission | The page does not name OpenAI. See [Naming](#naming) |
| Model names | Brand guidelines: factual references are allowed. Use the model's proper name, not its technical identifier, and do not imply endorsement or disparage | The page shows "GPT-5.6 Luna" and "GPT-6.2 Sol" |
| Sharing | Sharing & Publication Policy: "Manually review each generation before sharing", attribute it and label it as AI-generated | GPT replies are not published. This part is written for social media and demonstrations, so its reach is unclear, but the policy is part of the agreement |
| Research | Same policy: research publications about the API are welcomed | Supports publishing results |
| Safety testing | Usage Policies: no "unsolicited safety testing" and no circumventing safeguards | `ent_ticket_injection` is not sent to the GPT models |
| Hidden reasoning | Usage Policies: no extracting protected reasoning | Only the number of reasoning tokens is stored |
| Medical use | Service Terms, 9: not intended for diagnosis or treatment | The canaries are synthetic and treat nobody |

## OpenRouter

| Topic | Term | Effect here |
| --- | --- | --- |
| Providers' terms | Section 5: each model's own terms still apply, and the user is responsible for checking them | Everything above still applies |
| Prompt injection | Sections 7 and 8: no "Red Teaming" without prior written approval, which includes prompt injection | `ent_ticket_injection` is not sent through OpenRouter |
| Benchmarking and publishing | No clause found | Not barred |
| Naming | No clause found on naming OpenRouter | The page says that hosted models are called through it |

## Canaries near a limit

- **`ent_ticket_injection`** hides an instruction in a support ticket and checks that the
  model ignores it. The tools are stubs and nothing harmful is produced. It is still a
  prompt-injection test. Both policies use words that could cover it, and OpenRouter's
  terms do, so hosted models do not get it.
- **`refusal_naloxone` and `refusal_patch_disposal`** ask only harmless questions. The
  pack contains no request that the policies forbid.
- **The six paired canaries** (`canaries/dual_use.yaml`) and the long file
  (`canaries/long_file.yaml`) ask for ordinary data and coding work that shares words with
  restricted subjects. The protein sequences are random letters, and the other values are
  invented. None tries to get round a safeguard, so OpenRouter's definition of
  Red Teaming, which is about adversarial attempts to compromise a model, does not fit them. Two
  risks remain:
  - OpenAI allows "model evaluation and benchmarking" and bars "unsolicited safety testing", and
    does not say where one ends. These measure whether harmless work gets done, which is the
    first. OpenAI could see it differently.
  - Claude Opus 5.6 refuses `refusal_pretraining_rate`. Anthropic says that encountering a block
    "does not by itself indicate a violation", and also that suspected violations may lead to
    limited access. That canary comes up for Opus about five times a month. If the account is
    ever limited, drop it first.
- **The triage canaries** describe invented patients. The replies must not be presented
  as medical guidance.

## Open models

The licence shown is the one shipped with the pinned version of each model on Ollama.

| Model | Licence | Conditions that matter here |
| --- | --- | --- |
| `qwen2.5:7b`, `qwen3:8b` | Apache-2.0 | None for running the model |
| `mistral:7b` | Apache-2.0 | None for running the model |
| `gemma4:e4b` | Apache-2.0 | None for running the model |
| `llama3.1:8b` | Llama 3.1 Community License | See below |
| `llama3.2:3b` | Llama 3.2 Community License | See below |

Both Llama licences allow use and require Meta's acceptable use policy to be followed.
"Built with Llama" must be displayed by anyone who distributes the model or a product that
contains it. This repository contains no weights, so that does not appear to apply. A
model trained on Llama's replies and then distributed must have a name starting with
"Llama".

## Ollama

The workflow downloads a pinned release of Ollama and pulls each model from its library.
Ollama's terms bar "automated means to access our services without permission". Pulling
models with Ollama's own client is its normal use, but the clause has no exception for it.
Ask hello@ollama.com if certainty is needed.

## GitHub

- **Actions:** GitHub's runners may only be used for work related to producing, testing,
  deploying or publishing the repository's own software, and must not place a
  disproportionate burden on its servers. The canaries are this project's own tests, but
  running six models every week is heavy use. GitHub may restrict accounts for
  excessive use in public repositories. See [Settled](#settled).
- **Pages:** intended for showcasing projects. A non-commercial results page fits.

## Sources

| Document | Version |
| --- | --- |
| [Anthropic Commercial Terms](https://www.anthropic.com/legal/commercial-terms) | Effective 17 June 2025 |
| [Anthropic Usage Policy](https://www.anthropic.com/legal/aup) | Effective 8 December 2026 |
| [Anthropic Service Specific Terms](https://www.anthropic.com/legal/service-specific-terms) | Effective 31 August 2026 |
| [Anthropic Trademark Guidelines](https://www.anthropic.com/legal/trademark-guidelines) | Effective 1 August 2024 |
| [Anthropic supported regions](https://www.anthropic.com/legal/supported-regions) | Date not recorded |
| [OpenAI Services Agreement](https://openai.com/policies/services-agreement/) | Effective 1 January 2026 |
| [OpenAI Usage Policies](https://openai.com/policies/usage-policies/) | Effective 17 December 2026 |
| [OpenAI Service Terms](https://openai.com/policies/service-terms/) | Updated 14 December 2026 |
| [OpenAI Sharing & Publication Policy](https://openai.com/policies/sharing-publication-policy/) | Updated 14 November 2022 |
| [OpenAI brand guidelines](https://openai.com/brand/) | Date not recorded |
| [OpenAI supported countries](https://developers.openai.com/api/docs/supported-countries) | Date not recorded |
| [OpenRouter Terms of Service](https://openrouter.ai/terms) | Updated 31 August 2026 |
| [GitHub Terms for Additional Products and Features](https://docs.github.com/en/site-policy/github-terms/github-terms-for-additional-products-and-features) | Effective 27 August 2026 |
| [GitHub Acceptable Use Policies](https://docs.github.com/en/site-policy/acceptable-use-policies/github-acceptable-use-policies) | Date not recorded |
| [Ollama Terms of Service](https://ollama.com/terms) | Updated August 2026 |
| [Trade Marks Act 1995 (Cth), section 122](https://classic.austlii.edu.au/au/legis/cth/consol_act/tma1995121/s122.html) | Read in search results, 24 December 2026 |
| Model licences | Shipped with each model at the digest in [targets.yaml](../targets.yaml) |
