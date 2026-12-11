# Cameras

A camera change (`set_camera`) needs the file of its camera on the machine of the studio.

- Check each camera change with `get_frame`, before and after `set_camera`. The picture is the camera of the change, and the text names it (`Picture: camera A, Host.`).
- A tool can name a camera that it cannot read, or the text of `get_frame` can say that a camera file is not on this machine. Then read `reference/cameras.md`. It teaches `fetch_cameras`, `set_camera_media` and `missing_cameras`, and what to tell the person for each reason.
- The person can bring a finished video of several cameras with the file of each camera. Then read `reference/cameras.md` for `create_project`, `apply_camera_plan` and `start_preview`.
- Say that a camera change is in a video only after one of two proofs. `get_frame` shows that camera at that moment. Or a render with `covers_skipped` 0 passed its checks.
