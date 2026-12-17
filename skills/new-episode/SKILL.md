---
name: new-episode
description: Video Studio, a new recording. Use it when the person says "new episode", "I recorded a new episode", "add my video", "import my cameras", "here is the link to my recording", "I filmed it with two phones". It asks one question at a time. It asks for one video or 2 to 4 cameras, where the files are, who is on each camera, and her notes. Then it hands over to long-form or clips.
---

# New episode

The person has a new recording. You bring it in, you learn who talks, and you keep her notes for the edit.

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

0. **Fast words.** (only when `list_services` says `transcriber` "local") "Shall we connect Deepgram first? Then the words arrive in seconds instead of many minutes." Recommend yes. On yes, call `connect_service` and wait until it says connected. On no, go on.

1. **One file or one per camera?** "Is it one video, or one file for each camera?" Recommend one video, unless she says that she filmed with a phone or a camera on each person. Two to four cameras of one talk become one episode.
2. **Where are the files?** "Where is the video: on this computer, in Google Drive, or a link?" Recommend the upload page: it works from each computer.
   - The upload page: call `add_videos` with what she makes as `purpose`. Give her the page, or let the host open it. Wait until she says that the video is there, then call `add_videos` again with the same `session`.
   - A link or a path in her message: `import_video` for one video.
   - Cameras: get each file first, then question 3, then `import_cameras`.
3. **Who is on each camera?** (cameras only) "Who is on the first camera, and who is on the second?" Recommend the order of the files that she gave: the first file is camera A. The names go to `import_cameras` as `people`, in the order of `sources`.
4. **The name of the episode.** "What is the name of this episode?" Recommend the name of the file without its extension. Give it as `name`.

## While it comes in

- Call `studio_next` about each 15 seconds. Say the step and the percent in plain words ("The sound is in. Now the words: 40%."). Never say that it is ready before `studio_next` says so.
- The first run on a computer downloads the studio's tools. Say so one time.
- Use the wait. Ask the next question now:
  5. **Her notes.** "Do you have notes for this episode? Paste them, or say 'no notes'." Recommend notes with a time and what to do ("4:10 to 4:31 cut"). Keep her notes in the chat exactly as she wrote them. The long-form skill makes them edits.
  6. **What she needs.** "What do you need from it: the long version, clips, or both?" Recommend both, the long version first: a clip takes the cuts of the long version in its part.
- The import stops: say the reason from `studio_next` in one sentence. Offer to try again.

## Who talks

When `studio_next` says `setup_video`:

1. A video from cameras already has the names. Call `get_transcript` for the first minute and check that each name speaks its own words. When a name is wrong, ask her one time and fix it with `name_speaker`.
2. One video: call `setup_video` with `drop_fillers` false and `tighten_pauses` false. The long-form skill counts the ums and the pauses first, and she decides there.
3. When its answer has `questions` about speakers, ask about one speaker in each message: "Who says '<first words>'? I think it is the Host." Recommend the person who opens the talk as the Host. Then call `setup_video` again with `speaker_names`.
4. Call `open_editor` so that she sees her video. In a host that draws no editor, give her `web_url`.
5. Show one picture: `get_frame` at a moment where each person talks. Ask "Is this the right person on the picture?" Recommend yes when the text of the frame names the speaker who talks.

## Hand over

Say in two lines what is in the studio now: the episode name, its length, who talks, and her notes. Then ask "Shall I start the long version now?" and recommend yes. Use the `long-form` skill, or the `clips` skill when she wants clips only.

## Tools

- `studio_next`: the step, the progress and the reason when an import stops.
- `add_videos`: the upload page, and the videos that arrived.
- `import_video`: one video from a link, a path or a Google Drive file.
- `import_cameras`: 2 to 4 camera files of one talk, with the person on each one.
- `setup_video`: the speakers of a new video, and the questions about them.
- `name_speaker`: a name for one speaker.
- `get_transcript`: the words, to check who says what.
- `get_frame`: one picture, with the speaker at that time.
- `open_editor`: the editor, so that she sees the video.
- `list_projects`: the episode and its cameras after the import.
- `list_services`: the transcriber of the next import (a service, or this computer).
- `connect_service`: the page where she connects Deepgram.
