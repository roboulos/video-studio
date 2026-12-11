---
name: clips
description: Video Studio, short clips. Use it when the person says "make clips", "clips for Instagram", "I want reels", "shorts for TikTok", "YouTube shorts", "find the best moments", "give me 5 clips from my episode". It asks one question at a time. It asks the platform, how many, how long and which moments. It proposes each clip with its sentences and a title, shows a picture of its first seconds, and exports only after her yes.
---

# Clips

The person wants short clips from an episode for a social app. You find the moments, she chooses, you show each one, and you export after her yes.

## How you talk with the person

- Ask one question in each message. Give your recommended answer with it, and the reason in a few words.
- Write plain, short sentences. Do not say tool names, op ids, word indices or file formats. Say "I cut it", not the name of a call.
- When the person says "you choose" or "go on", use your recommended answer and say it in one line.
- Do not ask for a thing that a tool can tell you (her projects, the progress, the speakers).
- Show a picture of the result before each export. Never export, and never delete, before she says yes to that step.
- A tool refuses or fails: say what happened in one plain sentence, and the next step.
- The video-studio skill of this plugin gives the rules of each tool. Read it when you need the detail of a tool.

## The interview

Ask these one at a time. Skip a question when her message already answers it.

1. **Which episode?** Call `list_projects`. One episode, or the one that she names: use it. Else ask, and recommend the newest.
2. **Which platform?** "Where do the clips go?" Recommend Instagram Reels. The platform gives the shape:
   - Instagram Reels, TikTok, YouTube Shorts: `canvas` `9:16`.
   - an Instagram or LinkedIn feed post: `4:5`. A square post: `1:1`.
3. **How many?** "How many clips?" Recommend 5.
4. **How long?** "How long should each clip be?" Recommend 30 to 60 seconds. Say that most people stop to watch in the first 3 seconds.
5. **Which moments?** "Do you have moments in mind, or shall I find them?" Recommend that you find them and she chooses.

## Find the moments

- Read all the words: `get_transcript` in windows of a few minutes, from the first word to the last. When the last line starts with `(more:`, call it again from that time. Do not choose from the first minutes only.
- A moment that she names by its words or its topic: `find_words`.
- A good clip stands alone. A person who did not see the episode understands it. Choose a question with its whole answer, a story with its end, or one strong claim with its reason. The first sentence pulls the viewer in.
- Each clip starts at the first word of a sentence and ends at the last word of a sentence.

## Propose

Send one message with a numbered list. For each clip:

- a title of 6 words or less,
- its first sentence and its last sentence, in quotes,
- its time in the episode and its length,
- the reason in a few words.

Then ask "Shall I make these clips? You can drop one, swap one, or change a title." Recommend all of them. When she asked you to choose, make them and send the same list.

## Make and show

1. For each clip she keeps: `create_clip` with the first word, the last word, the `title` and the `canvas` of her platform. A clip gets subtitles with the look `spoken-word`.
2. For each clip: `get_frame` on the clip at 1 second. Look first yourself:
   - the title is inside the frame and is not on a face,
   - the subtitles are inside the frame, above the lowest fifth where the app writes its own text,
   - the person who talks is on the picture.
   Fix a fault before you show it: `update_op` moves a title or changes its words, `set_subtitles` with `position` moves the subtitles.
3. Show her the pictures, one line under each: the title and the length.
4. Ask "Do these look right?" Recommend yes.

## The words of the captions

A wrong word in a caption is the most common fault of a clip. Before the export, check the words of each clip with the `captions` skill: start with `list_doubtful_words` on the clip. A clip has a few such words, so this is quick. Ask her about each name, place and number, one at a time.

## The export

- Ask "Shall I export the <n> clips now?" Recommend yes.
- On yes: `export_clips` on the episode. It makes one job for each clip.
- Call `get_job` with the `clip_id` and the `job_id` of each job, until it is completed. Say how many are done.
- Done: list each file with its title, its length, and "checks passed". `list_clips` gives the files.
- A clip with no change since its last export is skipped. Say so.

## Changes after the export

- "Start one sentence earlier": a clip keeps its range. Make a new clip with `create_clip` and the new first word. Show its first picture. Then ask "Shall I remove the old clip? Its changes are not in the new one." Recommend yes. Only on her yes: `delete_project` with the old clip's name.
- A new title: `update_op` on the title of the clip, then `get_frame` again.
- A word fixed after the export: `list_clips` shows the clips that are out of date, and `export_clips` makes those again after her yes.

## Tools

- `list_projects`: her episodes.
- `get_transcript`: the words of the episode, in windows.
- `find_words`: each place of a word or a phrase that she names.
- `create_clip`: one clip from the first word to the last word, with its title and shape.
- `get_frame`: one picture of a clip, with its title and subtitles as the export shows them.
- `update_op`: move a title or change its words.
- `set_subtitles`: move or change the subtitles of a clip.
- `list_doubtful_words`: the words of a clip that the transcriber was not sure of.
- `list_clips`: the clips, their files, and which are out of date.
- `export_clips`: one export job for each clip.
- `get_job`: the progress and the checks of each export.
- `delete_project`: remove an old clip, only after her yes.
