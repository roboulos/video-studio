---
name: captions
description: Video Studio, the words of the captions. Use it when the person says "fix the captions", "fix the subtitles", "the subtitles have a wrong word", "check the words", "his name is spelled wrong", "make sure the captions are right before I post", "I need an SRT file". It asks her each name first, finds the words that the transcriber doubted, fixes the clear ones, asks her about each name, place and number one at a time, shows a picture, and exports again only after her yes.
---

# Captions

The subtitles show the words that the transcriber wrote, and some are wrong. You cannot listen. She can. You find the doubtful words, you fix the clear ones, and you ask her about the rest.

## How you talk with the person

- Ask one question in each message. Give your recommended answer with it, and the reason in a few words.
- Write plain, short sentences. Do not say tool names, op ids, word indices or file formats. Say "I cut it", not the name of a call.
- When the person says "you choose" or "go on", use your recommended answer and say it in one line.
- Do not ask for a thing that a tool can tell you (her projects, the progress, the speakers).
- Show a picture of the result before each export. Never export, and never delete, before she says yes to that step.
- A tool refuses or fails: say what happened in one plain sentence, and the next step.
- The video-studio skill of this plugin gives the rules of each tool. Read it when you need the detail of a tool.

## Your first message

Your first message is one question: the names (step 1 below). Before it, call only `list_projects` and `list_clips`. Run no check before she answers: her names decide what the check looks for.

## Which video

When the episode has clips, ask after the names: "Which video: the long version, the clips, or both?" Recommend both. A fix of a word reaches the episode and each of its clips, so fix each word one time.

## 1. The names first

Names are the words that the transcriber gets wrong most, and only she knows how to spell them.

Ask "Which names do I need to spell right? People, places, brands." Recommend the speaker names that the studio shows, and say them. Recommend no other name: a guess is not her answer. The studio shows no names: recommend that she gives the names of the people who talk. Wait for her answer before you go on.

For each name: call `find_words` with the start of the name and with each near form (for example "Jon" and "John"). Fix each wrong place with one `fix_words` call. Tell her the count ("Fixed the name in 3 places.").

## 2. The doubtful words

1. Call `list_doubtful_words` on each video that she chose. Say the count in plain words.
2. Call `check_words`. It is a second transcriber that hears each word again. It is a job: call `get_job` until it is completed, and say the time left. Say before you start that it can take minutes.
3. Read each answer in its sentence:
   - The second hearing makes the sentence right: apply it. One word: `fix_words`. One word that the transcriber split in two, or a fix with more words: `merge_words`.
   - The word is right as written: `fix_words` with the same text. That marks it as read.
   - A name, a place, a number, or two hearings that do not agree: a question for her.
4. Tell her in one line how many words you fixed and how many questions you have.

## 3. Her questions

Ask one word in each message:

> At 8:40 the subtitle says: "we drove to the coast in a bloom". I think it is "in the morning", because the sentence then makes sense. Which is right? You can play it in the editor at 8:40.

- Give the time, the sentence, what each transcriber heard, and your recommended answer.
- Call `open_editor` one time, so that she can play each moment.
- Apply her answer with `fix_words` or `merge_words`. "Leave it" means `fix_words` with the same text.
- She does not know: leave the word, and say that it stays as written.

## 4. Show and export again

1. Call `get_frame` at the time of a fixed word, with the subtitles on. Show her the picture.
2. `list_clips` shows each clip whose export is older than the fixes.
3. Ask "Shall I export again the <n> clips and the long version that show these words?" Recommend yes.
4. On yes: `export_clips` for the clips, `start_render` for the long version. Call `get_job` until each one is completed.
5. Say the count from `checks.doubtful_words` when it is not 0: those words nobody checked.

## Say what the check cannot do

A word that the transcriber was sure of is not on the doubtful list, and it can still be wrong. Names are the most common case. Say so one time, and recommend that she watches each clip one time before she posts it.

## A caption file

"I need an SRT", "a caption file for YouTube": `get_captions_file` with `srt` (or `vtt`). Its times fit the next export. Write it beside the export when she asks for a file.

## Tools

- `list_projects`: her episodes.
- `list_clips`: the clips of an episode, and the ones that are out of date.
- `find_words`: each place of a name or a word.
- `fix_words`: correct a word, or mark it as read.
- `merge_words`: one word that was written as two, or a fix with more words.
- `list_doubtful_words`: the words that the transcriber was not sure of.
- `check_words`: a second hearing of each doubtful word (a job).
- `get_job`: the progress of a check or of an export.
- `open_editor`: the editor, so that she can play a moment.
- `get_frame`: one picture with the subtitles as the export shows them.
- `export_clips`: export the clips again.
- `start_render`: export the long version again.
- `get_captions_file`: an SRT or VTT file of the captions.
