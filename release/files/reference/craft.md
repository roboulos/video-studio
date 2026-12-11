# Craft of an edit

Read this before you tell the person that an edit is complete. An edit is good when the person watches it one time and has nothing to correct.

- **Camera.** The person on the picture is the person whose words play. Check a camera change with `get_frame`: its text names the picture.
- **Listener shots.** A camera plan of the studio keeps each shot for 1.6 s or more. Do not add a camera change to a listener for a cough or a noise.
- **Cuts.** Each cut edge is in a pause. The tools move an edge out of a word and keep it 80 ms from that word. The note says the new times. Tell the person when an edge moved.
- **Sentences.** A cut does not remove half a sentence, unless the note asks for that.
- **Fillers.** `remove_fillers` cuts a filler only when a pause is beside it: 60 ms on each side, or 300 ms on one side. A filler that touches a word stays. Do not cut that filler by hand.
- **Pauses.** `remove_silences` with `natural` takes each silence of 800 ms or more, and 400 ms of it stay. Use it only when the person asks for a tighter edit.
- **Sound.** `add_intro` gives the intro a loudness of -16 LUFS. The check of an export fails when the picture and the sound differ by more than 40 ms.
- **Intro.** The intro plays first. When its shape is not the shape of the video, it sits on a blurred fill of itself.
- **Titles and subtitles.** A text and a caption are inside the frame, and they are not on a face. Look at a frame of the export before you say so.

A strong edit of an episode with two hosts has these properties. The camera follows each speaker. The talk that is not part of the episode is gone. The intro plays first. The checks of the export say `ok: true`, with 0 cuts inside words.

A weak edit has these faults. The camera goes to the host who made a noise. A cut is in the middle of a word. Nobody read the checks of the export.
