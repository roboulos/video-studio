# Services: fast words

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
