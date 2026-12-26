# 0014: Answers are validated JSON, shown only after validation

Status: accepted, 2026-12-26 (M2 slice 10). Records a choice made in the spec (section 10) and built in M2 slices 7 and 8. The spec's ADR list numbers it 0008.

## Decision

The answer model replies with JSON in a fixed shape, sent with the request as a JSON schema (`rag.service.RagOutput`): whether the sources answer the question, and up to 12 sentences of at most 600 characters, each citing up to 4 sources by label ("S1"). Nothing of the reply reaches the user until it has passed these checks:

| Check | On failure |
| --- | --- |
| The reply parses into `RagOutput` (one surrounding code fence is tolerated) | One repair request listing where the shape was wrong (locations and messages, never the values); a second failure ends the turn with an error |
| Every citation names a source that was shown | The sentence is dropped and counted |
| At least one sentence is left, and the model said the sources answer | Abstention: a fixed text, no citations |

The chat stream (ADR 0011) then sends status events while it retrieves and generates, the kept sentences as `token` events in quick succession, and the citations. A `token` event is a whole validated sentence, not a model token.

## Why

- **Every visible sentence has a verified source.** The product promise is document answers with verified citations. With free text streamed as it comes, the user would read a sentence before anyone knew whether its citation pointed at a real source, and a dropped sentence would have to vanish from the screen.
- **Abstention is a field, not a guess.** `answerable: false` is explicit. Parsing "I could not find..." out of free text would be fragile and language-dependent.
- **Small models need a shape to hold.** On qwen2.5:7b the schema and the checks gave, over the slice 9 baseline's 280 answers, no invalid output, no repair and no dropped sentence, and a citation validity of 1.00.
- **The audit and evaluation read the same structure.** Sentences and their citations are stored as they were shown; the judge (ADR 0012) checks each sentence against exactly the sources it cites.

## Costs of this choice

- **No text until the whole answer exists.** Time to first visible text is the whole generation: in the baseline a turn took 12.8 s at the median and 19.3 s at p95 on a 4-CPU machine, almost all of it the 7B model writing. Streamed free text would show its first words after the first tokens, in about a second.
- **Repairs cost a second call** when the shape is wrong, so a bad reply can double the wait. None was needed in the baseline; a weaker model or a longer answer may need more.
- **JSON tokens are overhead.** Keys, quotes and labels add tokens per sentence, which costs time on Ollama and money on a hosted model.

## Alternatives

- **Free text with inline citations, streamed.** Fast first text, but citations are checked only after the user has read the sentence, and a bad one can only be struck through afterwards.
- **A line-based format** (one sentence and its labels per line), each line validated and released as soon as it is complete. The spec names it as the fallback if time to first text becomes a problem. It keeps the guarantee per sentence and shows the first sentence after a few seconds, but gives up the schema the endpoint can enforce and makes the abstention signal a convention. The first change to make if users find the wait too long.
- **Constrained decoding without validation.** Guarantees the shape, not that citations name shown sources, so the citation check is needed either way.
