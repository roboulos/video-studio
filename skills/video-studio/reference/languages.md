# Captions in a second language

Read this when the person wants a caption file in a language that is not the spoken one.

- You translate. Call `get_transcript`: one line is one sentence, and the first line is sentence 0.
- Translate each sentence. Then call `add_subtitle_language` with a language tag (`es`, `de`, `pt-BR`) and `[{"index", "text"}]`.
- Send a long video in several calls. A call keeps the sentences that it does not name.
- `list_subtitle_languages` shows how many sentences have a translation, and how many translations are out of date. A sentence is out of date when its words changed after you translated it. Translate those sentences again.
- `get_captions_file` with `lang` gives that language as a file, in `srt` or `vtt`.
- A translation is for the caption file. The burned subtitles stay in the spoken language. Tell the person.
- `remove_subtitle_language` removes one translation. Use it when the person asks for that.
