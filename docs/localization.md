# Localization

The canonical repository ships `en-US` presentation. English is the working language of the repository; Chinese appears only as the data language of scenarios that declare `"data_language": "zh-CN"`.

A presentation-only locale may change labels, explanations, tutorial links, and annotations. It must not change fixtures, queries, prompts, embedding inputs, raw requests or responses, traces, scores, source IDs, result identities, or checksums.

The viewer hides its locale switcher when only one locale is installed. Missing keys fall back to `en-US` in the viewer and fail validation during development.

Any localized semantic input is a new scenario profile and requires its own Full Stack run, manifest, screenshots, and human acceptance.

## Data language versus presentation locale

A presentation locale changes how an existing scenario is displayed. The data language is a property of the scenario itself: it is the language of the fixtures, the questions, and the expected answers.

A scenario declares its data language with `data_language` in `scenario.json` (`en` by default, or `zh-CN`). A `zh-CN` scenario is its own scenario configuration, not a localized view of an English one. It needs its own registry entry, Full Stack run, manifest, screenshots, and human acceptance. Its README, docs, code, configuration keys, and CLI output remain English, and the public-safety scan allows CJK characters only in its `fixtures/` and `expected/` files. See [Public-safety contract](public-safety.md).
