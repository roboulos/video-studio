# Cameras

Read this when a tool names a camera that it cannot read, or when a project starts from camera files.

A camera change (`set_camera`) needs the file of its camera on the machine of the studio. A camera file can be on Google Drive, and Drive can refuse it.

## A camera file is not on the machine

- Check each camera change with `get_frame`, before and after `set_camera`. The picture is the camera of the change, and the text names it (`Picture: camera A, Host.`).
- When the text says that the file of a camera is not on this machine, the picture is the master. Call `fetch_cameras`, wait for its job with `get_job`, then look again.
- `fetch_cameras` brings each camera file to the machine. Its result has one row for each camera. `state: "local"` is good. For `refused` and `failed`, tell the person the `say` of that row. It is the reason, and what the person must do.
- When `start_render` or `export_clips` names a camera that it cannot read, no job starts. Tell the person the sentence, and offer the two ways:
  1. The person does what the sentence asks. Then call `set_camera_media` with the new link or path, and `fetch_cameras`.
  2. Export now with `missing_cameras: "master"`. The export shows the picture of the master in the place of that camera. Tell the person the count in `checks.covers_skipped`: those camera changes are not in this file.
- `set_camera_media` takes a file path, a link (`gdrive:<file id>` or https) or `upload:<id>`. It refuses a file that is no video, or that is too short for the camera changes, and it says the two lengths.
- The new file must be the same recording as before. The camera keeps its offset and its framing.
- Say that a camera change is in a video only after one of two proofs. `get_frame` shows that camera at that moment. Or a render with `covers_skipped` 0 passed its checks.

## What to tell the person for each reason

- Drive permits no more downloads of the file. Say: "Make a copy of the file in Drive and give me the link of the copy. Or give me the file from your disk."
- No permission, or Drive finds no such file: "Share the file with" and the account that the sentence names.
- Drive asks to wait: wait some minutes, then call `fetch_cameras` again.
- Another reason: say the reason as the tool gives it, and ask for the file from a disk.

## A project from a finished video with its camera files

Most projects come from `import_video`. Use the three tools below only when the person brings a finished video of several cameras, with the file of each camera.

- "Here is the finished episode, the two camera files and the transcript": call `create_project`. Give the finished video as `master`, the word file as `transcript`, and one entry for each camera in `cameras`.
- Each camera entry has an `id`, the `person` on it, its `media` (a path or `gdrive:<file id>`) and its `offset_sec`. `offset_sec` is the time of the camera file at the start of the master.
- `audio_media` is a sound file that replaces the sound of the master. `master_edl` is the camera plan that made the master. `apply_camera_plan` and the camera track of the editor need it.
- "Put the camera on the person who talks": when the person has a speaker plan file, call `apply_camera_plan` with its path. It compares the plan with the master. It adds a camera change only where the master shows a different camera. The answer has the count.
- A plan can put the camera on a wrong person for a short time. Look at some of its changes with `get_filmstrip`, and tell the person the count before the export.
- "The editor shows no picture" or "the preview is old": call `start_preview`. It makes the preview of the editor again, with each camera and the sound. It gives a job: wait for it with `get_job`.
