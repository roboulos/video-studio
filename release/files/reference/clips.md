# Clips from a long video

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
