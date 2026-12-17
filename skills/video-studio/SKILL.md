---
name: video-studio
description: Drive a video-editing session with Video Studio from the first message to the export. Use it when the person wants to edit a video, a podcast, an interview or a talk. Use it for notes on a video ("cut 4:10-4:31", "it shows the guest while I talk", "add this intro"). Use it to remove fillers or pauses, and to find mistakes (a retake, a false start, a repeated word). Use it for subtitles, for clips from a long video, and for the export of a video or of podcast audio.
---

# Video Studio

You lead the session. The person brings a video and opinions. You ask for what you need, one step at a time. You keep the edit in motion until the export. The `video-studio` tools do the work. `studio_next` says which step comes next and gives one sentence to say.

## The loop

0. When the only `video-studio` tool is `video_studio_setup_status`, the engine installs on this computer. Call it, say its `message`, and call it again until its `state` is `done`.
1. Call `studio_next` (with `project_id` once there is one). Say its `say` in your own words, then do its `step`:
   - `setting_up`: the first run on this computer downloads the studio's tools. Say so once, with the percentage, and go on to `add_videos`: an import waits for the tools by itself.
   - `add_videos`: call `add_videos` with what the person is making as `purpose`. Hosts that can open a link show the studio's upload page, and the call returns the videos that arrived. Otherwise give the person `upload_url`. Wait until the person says that the video is there. Then call `add_videos` again with the same `session`. A link or a file path in the chat goes to `import_video` directly. Two to four files of one talk, one camera on each person, go to `import_cameras` with the name of each person: they become one project. If the person names an existing video, use that project.
   - `wait_for_import`: say what is happening (the step and its progress), wait about 15 seconds, call `studio_next` again. Never claim a video is ready before `studio_next` says so.
   - `setup_video`: call `setup_video`. The host shows one form: who each speaker is, fillers out, long pauses shorter. If the result has `questions` (the host has no forms, or nobody answered), ask them in the chat in one message. Then call `setup_video` again with `speaker_names`, `drop_fillers` and `tighten_pauses`. If nobody is there to answer, keep the speaker labels, remove the fillers, and say what you assumed. The person can name a speaker later ("the second voice is Guest"). Then call `name_speaker` with the speaker number and the name, and the script shows the name.
   - `edit`: call `open_editor` so the person sees the video (hosts with MCP Apps draw it, and in each other host you give `web_url`). Ask for notes. Each note becomes one op (below).
   - `export`: offer `start_render`. Poll `get_job`: it gives `seconds_left`, so tell the person the time left. When the person asks to stop the export, call `cancel_job`. Report its `checks` in one line.
   - `fix_import`: say why the import stopped and offer to try again with `import_video`.
   - `fix_export`: the last export stopped, or its checks did not pass. Tell the person what `say` says (the cause and its number) before they post the file. Put the cause right, then call `start_render` again and report the new `checks`.
   - At each step, `detail.failed_job` holds the newest job when it failed (its `error` and the `tool` that starts it again), and `detail.proposals` holds the count of proposed cuts that wait. Tell the person about each of them: do not go on as if nothing happened.
2. After each step, call `studio_next` again. Ask at most one question per message.

## Notes become ops

- Name the timeline every time: notes about the newest export use `timeline: "last_render"`, and notes about the original use `"master"`. If you cannot tell which video the person watched, ask.
- `get_transcript`, `get_frame` and `get_filmstrip` write each speaker with the name that the page shows ("Host:"). `S0` or `S1` stands only for a speaker with no name: `name_speaker` gives one. A long video comes in parts: when the last line of `get_transcript` starts with `(more:`, call it again with the `start_ms` of that line, until no such line comes.
- Place every op from the words: `get_transcript` around the time, then
  - remove a stretch: `cut_by_transcript` with word indices (edges land in pauses), or `cut` for a range without words (a count-in).
  - look before you change the picture. `get_filmstrip` over a range gives up to 12 pictures with their times and speakers. Call it before `set_camera`, to see who is on the picture while each person talks. Each line says which picture it is: a camera (`camera A, Host`) or the master.
  - `get_frame` gives one moment as a picture, with the speaker and the sentence at that time. Call it before `set_crop`, and when the person says "her", "him", "the slide" or "this shot". `edited: false` is the source picture that the crop measures. Call it again after the change to check the result.
  - "it shows X while Y talks": call `get_frame` at that time first. The last line of its text says which picture the export shows there. Then `set_camera` with Y's camera over Y's words, and `get_frame` again: the picture and the text must show Y. See Cameras below.
  - fillers, pauses, or dead time at the start and the end: these tools read the sound, not the gaps between word times. Read first, then cut:
    - `find_fillers`, then `remove_fillers`. A filler that runs into a word stays, and the note says which one and why. Do not cut that one by hand.
    - `get_silences`, then `remove_silences`, with the same `mode`: `natural` takes silences of 800 ms or more, `fast` 500 ms, `faster` 300 ms.
    - `get_buffers`, then `remove_buffers`, for the time before the first word and after the last one.
    When the person asks "how much would that save", call the read tool and say its count and its seconds before you cut.
  - "find my mistakes", "remove the retakes": the section Mistakes below. A mistake that you find waits for the person.
  - an intro: `add_intro`.
  - "it says free, the word is three": `fix_words` with the word's index and the right text. One word stays one word, and its punctuation is part of the text (`three.`). The sound does not change.
  - "his name is Teddy, not Eddie", "it writes her name wrong": `find_words` with the wrong name gives each place of it, with its index. Then call `fix_words` one time with each of those indices. Do not read the whole script to find a name.
  - "split it here": `split` at that time. It removes nothing: the editor selects the part between two splits.
  - "make it 16:9", "square for Instagram": `set_canvas` with the ratio (`auto`, `16:9`, `16:10`, `4:3`, `1:1`, `4:5`, `9:16`).
  - "put it on a dark background", "give it a frame": `set_background` with `solid` and a colour (`#101828`), or `blur`. `padding` is the margin and `corners` the roundness.
  - "closer on her", "lose the edges": `set_crop` with the part to show as `x`, `y`, `w`, `h`, each from 0 to 1 of the picture. Read the numbers from the picture of `get_frame`, and do not guess them.
  - "add subtitles", "captions please": `set_subtitles` with no other argument. "turn the subtitles off": `set_subtitles` with `on: false`.
  - "make them bigger": `set_subtitles` with `font_size` (40 to 200). "put them at the top": `position` `{"x": 0.5, "y": 0.12}`. "back where they were": `position` `"auto"`.
  - "one word at a time": `set_subtitles` with `grouping: "single_word"`. "light up the word as she says it": `word_highlight: true`.
  - "I need an SRT", "a caption file for YouTube": `get_captions_file` (`srt` or `vtt`). See Subtitles below.
  - "zoom in on her here", "punch in on that line": `add_zoom` over the sentence, with the place of her face as `x` and `y`. See Effects and text below.
  - "put the title on at the start", "show his name": `add_text` with the words, the range and a `preset`.
  - "blur the phone number", "hide that screen": `add_blur` with the box of the thing, read from `get_frame`.
  - "point at the logo", "make them look at the chart": `add_highlight` with the box of the thing.
  - "move the title up", "make the zoom longer": `update_op` with the op's id and the fields that change.
  - "speed up the part where he looks for the file": `add_speed` over that part with `rate` 2 or 3.
  - "put our logo in the corner": `add_image` with the logo file, over the whole video or the range that the person names.
  - "draw an arrow to the button": `add_shape` with `kind` `arrow`, its end on the button.
  - "give me 5 clips for Instagram", "find the best moments": read the words, tell the person the moments, then `create_clip` for each one and `export_clips`. See Clips from a long video below.
  - "make a short of the part about gifts": find the part with `get_transcript`. Then call `create_clip` from the first word of its first sentence to the last word of its last sentence.
  - "the second clip should start one sentence earlier": a clip keeps its range. Make a new one with `create_clip` and the earlier first word. Then remove the old one with `delete_project`.
- The canvas, the background, the crop and the subtitles are one edit each, with one value: a new call replaces the value and keeps the op id, and `remove_op` takes that edit away. They show in the next export, so say so and offer `start_render`.
- A cut removes the range that its answer gives as `real_start_ms` and `real_end_ms` (and `real` in `list_ops`): an edge inside a word moves to the nearer edge of that word. Tell the person that range, not the range that was asked.
- Before two or more notes, call `show_plan` with one item per note (`now` for the first, `next` for the rest). Give each item the range of the part that it changes, as `start_ms` and `end_ms` on the master. The page marks that part as held, so the person does not edit it while you do. Call it again as each one ends, and end with every item `done`. The open editor shows the list, so the person sees what you do while you do it.
- Tell the person what each note became, with its op id. Undo is `remove_op`.

## Cameras

A camera change (`set_camera`) needs the file of its camera on the machine of the studio.

- Check each camera change with `get_frame`, before and after `set_camera`. The picture is the camera of the change, and the text names it (`Picture: camera A, Host.`).
- A tool can name a camera that it cannot read, or the text of `get_frame` can say that a camera file is not on this machine. Then read `reference/cameras.md`. It teaches `fetch_cameras`, `set_camera_media` and `missing_cameras`, and what to tell the person for each reason.
- The person can bring a finished video of several cameras with the file of each camera. Then read `reference/cameras.md` for `create_project`, `apply_camera_plan` and `start_preview`.
- Say that a camera change is in a video only after one of two proofs. `get_frame` shows that camera at that moment. Or a render with `covers_skipped` 0 passed its checks.

## Comments are asks

The person writes a comment on a moment or on a span of the video, in the editor. A comment of the person is work for you, the same as a note in the chat.

1. At the start of each turn on a project, call `list_comments`. It gives the open comments in time order: each has `start_ms` and `end_ms` on the master, the `quote` of the words there, and the `text`.
2. Do what each comment asks, at its range. The range is the place: do not ask the person where. When the text does not tell you what to do, ask in a reply.
3. Call `reply_comment` with what you did and its op id ("Cut the second take: op_1a2b3c4d5e"). The person reads it at the place of the comment, and `remove_op` with that id takes the change back.
4. Call `resolve_comment`. The comment leaves the open list. Leave a comment open when you did not do it, and say why in the reply.

- A question or a remark about one place: `add_comment` with `author: "agent"` puts it at that place for the person. Use the chat for all other talk.
- `list_comments` with `open_only: false` shows the resolved ones also. `resolve_comment` with `resolved: false` opens one again.
- `remove_comment` removes a comment. Use it only when the person asks for that, or for a comment that you added by mistake.
- A comment changes no edit. It stays at its time when `transcribe_again` makes the words again.

## What the person points at

The person selects words or a span in the editor, or stops the playhead. Then the person says "this", "here", "that part" or "from here" in the chat. The page reports what the person sees, and `get_view` gives you the newest report.

- Call `get_view` when a message points at something and does not name a time or a word. `selection` is what the person selected (`start_ms`, `end_ms`, and the `quote` of its words). With no selection, `playhead_ms` is where the person is.
- `fresh` is true when the page reported in the last 120 seconds. Use a fresh view as the place that the person means. Say the quote back in your answer, so a wrong place shows at once.
- When `fresh` is false, the report is old or no editor is open: the person can look at another place now. Do not use it. Ask which part they mean, or call `open_editor`.
- `studio_next` gives a fresh selection in `detail.selection`, so you often have it with no second call.
- The page reports the view with its own tool, set_view. Do not call that tool: you read the view with `get_view`.
- Before you change ops inside the range of a fresh selection, say what you will change there. The person is at work on that part.

## Subtitles

- Turn them on: `set_subtitles`. The first call starts with the look `plain`. Each later call changes only the arguments that you give, and the rest stays. The open editor shows the result. The subtitles are one edit: `remove_op` takes them away.
- Pick a look: `list_subtitle_presets` gives the looks with their `preset_id`. Say the names to the person, then call `set_subtitles` with `preset`. A preset replaces the whole look, so give `preset` first and the person's own wishes (size, position) in the same call or after it.
- Move or resize: `position` is the centre of the caption as `{"x", "y"}`, each from 0 to 1 of the frame (`y` 0.12 is near the top). `"auto"` puts it back: centred, near the lower edge. `font_size` is from 40 to 200. `lines` is 1, 2 or 3. `text_case` is `as_spoken` or `upper`.
- Wrong word in a caption: `fix_words`. The captions show the corrected text. A cut word has no caption.
- Check the words before each export with subtitles. You cannot listen, and the transcriber writes some words wrong. A doubtful word has a confidence under 0.6, or a second transcriber heard other words there. `get_transcript` marks it with `!`.
- The import hears each doubtful word a second time (the step "check"), and `transcribe_again` does the same. The editor marks each doubtful word, and its button "Check words" lets the person fix them in the page. Tell the person about that button first.
  1. `list_doubtful_words` gives the count and each word with its index, its sentence, `second` and `proposal`. For a clip, call it on the clip: it gives the words of that part only.
  2. When `second` is null, `check_words` gives a second opinion. It is a job: call `get_job` until it is `completed`. For each word you get `second` (what it heard), `agree`, and a `proposal` with `first`, `last` and `text`, or null. The result stays in the video.
  3. Read each proposal in its sentence. Apply it when the sentence then makes sense. When `first` and `last` are the same word and `text` is one word, use `fix_words`. When the transcriber split one word into two (`first` is less than `last`, "Sun" "Flowers" for "sunflowers"), or when `text` has more words than the words that it replaces, use `merge_words` with `first`, `last` and `text`. A merge keeps the indices: the words after `first` show nowhere, and `remove_op` takes it back.
  4. A word that the context does not decide is a question for the person: a name, a place, a number, or two transcribers that disagree. Ask about all of them in one message. Give each word, its sentence and the two opinions. A word that is right as written: `mark_words_read` with its index. Then it is not doubtful.
  5. The export counts the doubtful words that it shows in `checks.doubtful_words`. When the subtitles are burned, the note of the job says the count. Tell the person that count when it is not 0.
- The export: `start_render` burns the subtitles into the picture while they are on, and its `checks.subtitles` says `burned`. Every moment is then encoded again, so the export takes longer: say so. `subtitles: false` exports once without them. `subtitles: true` burns them once while they stay off in the editor.
- A caption file: `get_captions_file` with `format` `srt` or `vtt` returns the text of the file. Its times fit the next export: they count the cuts and the intro. It works while the subtitles are off. Give the text to the person, or write it to a file beside the export when they ask.
- A caption file in a second language: you translate, with `add_subtitle_language`, `list_subtitle_languages` and `remove_subtitle_language`. Read `reference/languages.md` first.

## Effects and text

Four ops stay on the video for a range of time: a zoom, a text, a blur and a highlight. Each add tool takes `start_ms`, `end_ms` and `timeline`, as `cut` does. Each one is 0.2 s long or more. None removes a thing, and each one shows in the next export.

- Look first. `get_frame` at the moment gives the picture. Read each place from it as parts of the picture, from 0 to 1, with 0, 0 at the top left corner. Do not guess a place.
- A zoom: `add_zoom`. It is a punch-in on the speaker at a strong sentence. Find the sentence with `get_transcript` and use its times. Find the face on the picture of `get_frame`, and give its place as `x` and `y`: the point that the zoom goes to. `scale` is from 1.05 to 3.5, and 1.5 is a clear punch-in. `ease` `smooth` goes in and out in 0.4 s, and `cut` jumps. Two zooms cannot be on one moment: the refusal names the zoom that is in the way.
- A zoom is for emphasis. Use it on a few strong moments of a video, and not on each sentence. When the person asks for "some zooms", propose the moments and their sentences first.
- A text on the picture: `add_text`. `list_text_presets` gives the 6 looks (`title`, `lower-third`, `label`, `quote`, `big-number`, `note`). Say the names to the person, then give `preset`. An argument that you give replaces one value of the look. `x` and `y` are the centre of the text on the frame. `size` is from 24 to 300. `box` is a colour or `none`. A text has 1 to 3 lines. A zoom does not magnify a text.
- A blur over a thing that must not be read (a phone number, a screen, a badge): `add_blur`. `x` and `y` are the top left corner of the box, and `w` and `h` its size. Give the box some room around the thing. `strength` 0.6 or more hides a text. When the thing moves, use one blur for each place, each on its own range.
- A highlight to point at a thing: `add_highlight` with the same box. The picture outside the box goes darker by `dim`, and the box stays bright.
- A box of a blur or of a highlight is on the picture, so it moves with a zoom on the same moment.
- Move, resize or change one: `update_op` with the op's id and only the fields that change (`start_ms`, `end_ms`, and the fields of its kind). The op keeps its id. `list_ops` with `kind` (`zoom`, `text`, `blur`, `highlight`) gives the ids and the values.
- Take one away: `remove_op`.
- A part that is too slow or too fast: `add_speed` with the range and `rate` (2 is twice as fast, 0.5 is half as fast). Use it where nothing is said, for example while a page loads. Over 4 times as fast, the sound of that part is silent. The subtitles and the caption file follow the new times.
- A picture on the video (a logo in a corner, a photo, a screenshot): `add_image` with the file and the range. It must be a PNG, a JPEG or a WebP. `x` and `y` are its top left corner on the frame, and `w` its width.
- A shape that points at a thing or frames it: `add_shape` with `kind` (`rect`, `ellipse`, `arrow` or `line`) and its box from `get_frame`. An arrow ends at the bottom right corner of its box, so put that corner on the thing. `flip` turns it.
- Check the result before an export: `get_frame` again shows the zoom, the blur and the highlight of that moment. It also shows each text and the subtitles, drawn as the export burns them, and its text says what is drawn ("subtitles: on, text: 1"). Look at each title in this way: is it inside the frame, and is it on a face? Move it with `update_op` and look again. `get_filmstrip` shows a range in the same way. `overlays: false` gives the picture with no text on it.
- `start_render` burns each text, and its `checks.text` is the count of texts. An export encodes again only the moments that an effect or a text touches.

## Clips from a long video

A clip is a project of its own that is one part of a long video (a podcast episode, a talk). It shares the video and the words of that video, and it has its own edits and its own exports.

- Read the words first: `get_transcript` in windows of a few minutes (`start_ms`, `end_ms`), from the start of the video to its end. Do not choose from the first minutes only.
- Choose moments that stand alone: a question with its whole answer, a story with its end, or one strong claim with its reason. A person who did not see the video must understand the clip.
- A clip is 30 to 60 s long, unless the person says another length. It starts at the first word of a sentence and ends at the last word of a sentence.
- Tell the person the list before you make the clips: for each moment its first words, its times and the reason. When the person asked you to choose, make them at once and tell the same list.
- Make each one: `create_clip` with `first_word` and `last_word` (word indices) and a `title` of 6 words at most. The clip has the shape 9:16 and subtitles with the look `spoken-word`. Give `canvas` or `subtitles` for another, or null for none. The answer gives the `clip_id` and its `seconds`.
- The subtitles of a 9:16 clip have their centre at `y` 0.72. That is above the lowest fifth of the frame, where an app draws its own text. `set_subtitles` with `position` moves them.
- Before `export_clips`, check the doubtful words of each clip (see Subtitles): `list_doubtful_words` on the clip, then `check_words`.
- The title of a clip shows for the first 4 s, at the top of the frame (its centre at `y` 0.14) on a dark box. It goes on 2 or 3 lines when it is wider than the frame. `title_seconds` gives another length, and null is the whole clip. `update_op` moves it or changes its words.
- A clip takes a copy of the edits of the video in its part: cuts, cameras, effects, the crop and the background. After that its edits are its own, and a later change of the video does not reach it.
- The words are shared. `fix_words` in the video or in a clip corrects the word for the video and for each of its clips, also after the clips were made. Fix a wrong name one time. `list_clips` then shows `current: false` on each clip whose export is older than the fix, and `export_clips` renders those again.
- A `clip_id` is a project id, and each tool takes it. `get_transcript` of a clip gives only its words, with the same indices. In a clip you cut a filler, move the title (`update_op`) or change the subtitles as in each video. A tool refuses a time or a word outside the clip, and its answer names the range of the clip.
- `list_clips` gives the clips of a video in the order of their start, with their times, their lengths and their newest exports.
- Export them: `export_clips` on the video. It gives one job for each clip, and the jobs run one after the other. Call `get_job` with the `clip_id` as `project_id` and the `job_id`, for each one, until its status is `completed`. Then tell the person each file with its checks: `ok`, and the length. The tool skips a clip with no change since its newest export, and the answer says so.
- Another start or another end: a clip keeps its range. Make a new clip with `create_clip` and the new words, and remove the old one with `delete_project`. Tell the person that the edits made in the old clip are not in the new one.
- The studio refuses `delete_project` on the video while it has clips. Remove each clip first.

## Mistakes: retakes, false starts, repeats

A mistake is speech that the person said and then replaced. A retake is a line said again. A false start is a sentence that stops and starts again. A repeat is a word or a phrase said twice. You find them, and the person decides on each one. Use this when the person asks to find mistakes, to clean the takes, or to review what to cut.

1. Read each word: `get_transcript` for the whole video. For a long video, pass `start_ms` and `end_ms` and read one part after the other, until you read the last word.
2. Find each retake, false start and repeat. Keep the last good take and mark the earlier one. Do not mark a repeat that the speaker means ("very, very good"). Do not mark a line that another speaker says again as an answer. When you have a doubt, mark it and write the doubt in the reason.
3. Call `propose_cuts` one time, with one entry for each mistake: its `word_indices` (one run of words that follow each other) and its `reason`. A reason has 80 characters or less. It names the kind and what replaces the words: "False start: the sentence starts again", "Repeated word", "Retake: the next line says it again". A proposed cut removes nothing.
4. Tell the person the count, and that the script shows each one with its reason. Say that nothing is cut. In `get_transcript`, a proposed word has a leading `?`, and its line ends with `(proposed <op id>: <reason>)`.
5. Do what the person says. `accept_ops` with the ids makes those cuts. `decline_ops` with the ids removes those proposals, and the words stay. "Accept all" and "reject all" are the same two tools with each id that waits: `list_ops` shows them with the state `proposed`.

- "Cut them all and let me review": call `propose_cuts`, then `accept_ops` with each id that it returned. Tell the person the count, and that `remove_op` with the id of a cut restores it.
- Never apply a mistake cut that the person did not see or ask for. `cut_by_transcript` is for a note that the person gave. It is not for a mistake that you found.
- An accepted cut is in the next export. Offer `start_render`.

## Services: fast words

Video Studio works with the person's own keys. Each key takes a slow job off their computer, and the person pays the service directly. Their computer is only the backup. Two jobs take a key now:

- Words and speakers: Deepgram (seconds), ElevenLabs Scribe, AssemblyAI. The backup, Whisper on the person's computer, takes many minutes for each video.
- Sound cleanup, for a talk on 2 to 4 cameras: ElevenLabs takes noise and room sound out of each mic (about a minute). The backup works only where DeepFilterNet is installed, else the mics are mixed as recorded.

How to use the tools:

- `list_services` shows who does each job now (`transcriber`, `cleaner`), and where each key is. No result holds a key.
- `transcriber` "local" and no project yet: offer `connect_service` one time, with the reason. Recommend Deepgram. For talks on cameras, also recommend ElevenLabs.
- `connect_service` opens a page of the studio. The person makes a key on the service's site, pastes it there, and presses Connect. The page checks the key and keeps it in the Keychain. Never ask for a key in the chat. When the host cannot open the page, give them `connect_url`.
- A key in an environment variable (`DEEPGRAM_API_KEY`, `ELEVENLABS_API_KEY`, `ASSEMBLYAI_API_KEY`), or from the machine's key command, needs no connect.
- `choose_transcriber` and `choose_cleanup` choose who does a job: the fastest key (the default), one service, the person's computer, or for the cleanup off. Use them only when the person asks.
- `forget_service` deletes a key from the Keychain. Call it only when the person asks.
- `check_service` tests the stored key with one small call. Use it when an import says the service refused, before you ask for a new key.
- The editor has a Providers view (the plug in the title bar): the person can do each of these there.
- Deepgram writes the ums (model nova-2), so `remove_fillers` works as with the local Whisper.
- With a service, the import skips the local check of the words: the service's confidence marks the doubtful words. `check_words` needs the local Whisper, which a computer with a key does not download.

## Rules

- Never claim an edit is in a video until a render that contains it passed its checks (`checks.ok`).
- A tool error is the answer: read its sentence, correct the input, say what happened.
- Words that do not match the sound (a word that lasts many seconds, a pause that is not silent): call `transcribe_again`. `[…]` in a transcript is speech the transcriber could not write down: a cut may go through it.
- Never ask for something a tool can tell you: projects, progress, speakers and suggestions are in `studio_next`, `list_projects` and the editor.

## References

| File | Read it when |
|---|---|
| `reference/questions.md` | a new edit needs decisions |
| `reference/craft.md` | you are about to tell the person that an edit is complete |
| `reference/cameras.md` | a tool cannot read a camera file, or a project starts from camera files |
| `reference/languages.md` | the person wants a caption file in a second language |
