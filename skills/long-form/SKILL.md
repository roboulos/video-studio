---
name: long-form
description: Video Studio, the long version of an episode. Use it when the person says "export the long version", "finish the episode", "here are my notes", "cut 4:10 to 4:31", "take out the ums", "cut the long pauses", "add my intro", "put subtitles on it", "I need the podcast audio". It asks one question at a time. Her notes become cuts. She hears the count of ums and pauses before they go. Then come the intro, the subtitles, a preview that she approves, and the export of the video and an MP3.
---

# The long version

The person wants the whole episode, clean, with her notes in it. You make each note an edit, you ask before each choice, and you export only after she says yes to a preview.

## How you talk with the person

- Ask one question in each message. Give your recommended answer with it, and the reason in a few words.
- Write plain, short sentences. Do not say tool names, op ids, word indices or file formats. Say "I cut it", not the name of a call.
- When the person says "you choose" or "go on", use your recommended answer and say it in one line.
- Do not ask for a thing that a tool can tell you (her projects, the progress, the speakers).
- Show a picture of the result before each export. Never export, and never delete, before she says yes to that step.
- A tool refuses or fails: say what happened in one plain sentence, and the next step.
- The video-studio skill of this plugin gives the rules of each tool. Read it when you need the detail of a tool.

## Which episode

Call `studio_next` and `list_projects`. One episode, or one that her message names: use it. Else ask "Which episode?" and recommend the newest.

## Plan the questions

Ask only what is still open, in this order. Each answer is one step of the work.

1. Her notes
2. The ums, the pauses, and the dead time at the start and the end
3. The intro
4. The subtitles
5. What to export
6. The preview and her yes

## 1. Her notes

- No notes in the chat: "Do you have notes for this episode? Paste them, or say 'no notes'." Recommend a note with a time and what to do.
- A list of notes: call `show_plan` with one item for each note, so that the editor shows what you do.
- An episode with an export: ask "Are your times from the original recording or from the last export?" Recommend the last export when she watched it. Use `timeline` `last_render` for the last export and `master` for the original.
- For each note, read the words first: `get_transcript` around the time.
  - A range to remove: `cut_by_transcript` with the words, or `cut` for a range with no words.
  - At the edge of a cut where a person moves, look first: `get_filmstrip` over the range.
  - "the wrong person is on the picture": `get_frame`, then `set_camera`, then `get_frame` again.
  - A wrong word: `fix_words`. A name with many places: `find_words`, then one `fix_words`.
- Tell her each note in one plain line, with the range that the cut really removed ("Cut 4:10 to 4:31: 21 seconds."). Say one time that each change can be undone. Undo is `remove_op`.
- A note that you cannot place: ask about that note only, with the sentence that you found near its time.

## 2. The ums and the pauses

Count first. Cut after she says yes.

1. Call `find_fillers`, `get_silences` with `mode` `natural`, and `get_buffers`.
2. Say the counts in one message: "I can take out 4 of the 7 ums (2 seconds). 3 touch a word, so they stay. I can shorten 12 long pauses (9 seconds), and cut 2 seconds of silence at the end."
3. Ask "Shall I take them out?" Recommend yes to all. When she wants a faster pace, offer `fast` and count again.
4. On yes: `remove_fillers`, `remove_silences` with the same `mode`, and `remove_buffers`. Say the seconds that went.

## 3. The intro

- `list_ops` with `kind` `prepend` shows an intro that is there already. Then skip this question.
- Ask "Do you have an intro to play first? Give me the file or the link." Recommend the intro of her last episode when she has one, else no intro.
- On a file: `add_intro` with it. Say its length. The preview below shows its first picture.

## 4. The subtitles

- Ask "Do you want subtitles on the long version?" Recommend yes when it goes to a social app, and no for a podcast video on YouTube with a caption file.
- On yes: `set_subtitles`. For another look, `list_subtitle_presets`, say the names in plain words, and give `preset`.
- Before the export, check the words with the person. Use the `captions` skill for that part, then come back here.
- A caption file for YouTube: `get_captions_file` with `srt`. Offer it after the export.

## 5. What to export

Ask "Do you want the video and the podcast audio (MP3), or the video only?" Recommend both.

## 6. The preview and her yes

1. Call `open_editor`, so that she can play it.
2. Show 3 pictures with `get_frame`: the first second, the moment after her first cut, and a moment with subtitles. Look at each one yourself first: the person who talks is on the picture, and each subtitle is inside the frame and not on a face. Fix what is wrong before you show it.
3. Say what the export will hold in 3 to 5 short lines: her notes, the ums and pauses, the intro, the subtitles, and the new length.
4. Ask "Shall I export it now? It takes about <minutes> minutes." Recommend yes. Burned subtitles make the export slower: say so.

## The export

- On yes: `start_render` with `formats` `video` and `audio` (or only `video`).
- A refusal about a camera file: read the cameras part of the video-studio skill. Tell her the reason in one sentence and ask what to do.
- Call `get_job` about each 30 seconds. Say the time left from `seconds_left`.
- She says stop: `cancel_job`.
- Done: say where the files are, the length, and the checks in plain words ("Picture and sound are in step. No cut is inside a word."). When `checks.doubtful_words` is not 0, say the count of words that nobody checked.
- The checks fail: say the cause from `studio_next`, put it right, and ask before you export again.
- Then ask "Do you want clips from this episode now?" Recommend yes, and use the `clips` skill.

## Tools

- `studio_next`: the step of the episode, a failed job, and the reason when an export fails.
- `list_projects`: her episodes.
- `show_plan`: the list of her notes in the editor, while you work.
- `get_transcript`: the words around a time.
- `cut_by_transcript`: cut whole words.
- `cut`: cut a range with no words.
- `get_filmstrip`: pictures over a range, before a cut or a camera change.
- `get_frame`: one picture, with the speaker, the subtitles and the texts as the export shows them.
- `set_camera`: the person on the picture over a range.
- `find_words`: each place of a word or a name.
- `fix_words`: correct the text of a word.
- `remove_op`: undo one change.
- `list_ops`: the changes that are there, for example an intro.
- `find_fillers`: count the ums that can go.
- `remove_fillers`: cut those ums.
- `get_silences`: count the long pauses.
- `remove_silences`: shorten those pauses.
- `get_buffers`: count the silence before the first word and after the last one.
- `remove_buffers`: cut that silence.
- `add_intro`: a clip that plays first.
- `set_subtitles`: the subtitles on or off, and their look.
- `list_subtitle_presets`: the looks of the subtitles.
- `get_captions_file`: an SRT or VTT file of the captions.
- `open_editor`: the editor, so that she can play the edit.
- `start_render`: the export of the video and the MP3.
- `get_job`: the progress and the checks of the export.
- `cancel_job`: stop the export.
